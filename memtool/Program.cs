using System;
using System.Diagnostics;
using System.Globalization;
using System.Linq;
using System.Text;
using System.Threading;
using Microsoft.Diagnostics.Runtime;

// sdvmem -- ClrMD reader for Stardew Valley's fishing state.
//
// Modes:
//   (default)            stream JSON lines at ~60 Hz on stdout
//   --once               print one snapshot and exit
static class Program
{
    const string BobberBar = "StardewValley.Menus.BobberBar";
    const string FishingRod = "StardewValley.Tools.FishingRod";

    // Accept game executables only. Never select the fishing helper or mod manager.
    static int FindGamePid()
    {
        long best = 0;
        int pid = 0;
        foreach (var name in new[] { "Stardew Valley", "StardewModdingAPI", "StardewValley" })
        {
            foreach (var p in Process.GetProcessesByName(name))
            {
                using (p)
                {
                    try
                    {
                        long bytes = p.WorkingSet64;
                        if (!p.HasExited && bytes > best && bytes >= 50_000_000)
                        {
                            pid = p.Id;
                            best = bytes;
                        }
                    }
                    catch { }
                }
            }
        }
        return pid;
    }

    static int Main(string[] args)
    {
        bool once = args.Length == 1 && args[0] == "--once";
        if (!once && args.Length > 0) return 1;
        int pid = FindGamePid();
        if (pid == 0)
        {
            Console.Error.WriteLine("Stardew Valley is not running.");
            return 2;
        }
        using var dt = DataTarget.AttachToProcess(pid, suspend: false);
        if (dt.ClrVersions.Length == 0) { Console.Error.WriteLine("no CLR found"); return 2; }

        string? dac = FindDac(pid, dt.ClrVersions[0].Version.ToString());
        using var rt = dac != null
            ? dt.ClrVersions[0].CreateRuntime(dac, ignoreMismatch: true)
            : dt.ClrVersions[0].CreateRuntime();
        var heap = rt.Heap;
        // ---------- streaming mode ----------
        var reader = new FishingReader(rt, heap) { GamePid = pid };
        // The mod config lives next to the game's executable, i.e. in the same folder
        // as the process whose CLR we just attached to.
        try
        {
            reader.SetGameDir(System.IO.Path.GetDirectoryName(
                Process.GetProcessById(pid).MainModule?.FileName));
        }
        catch { }
        reader.Resolve();

        if (once)
        {
            Console.WriteLine(reader.Snapshot());
            return 0;
        }

        var sw = Stopwatch.StartNew();
        var sb = new StringBuilder(512);
        var stdout = Console.OpenStandardOutput();

        // Windows' default timer granularity is 15.6 ms, so Thread.Sleep(16) actually
        // sleeps ~31 ms and the stream runs at half the intended rate. That directly
        // halves the control loop's sampling rate during the minigame.
        bool timerRaised = false;
        try { timerRaised = TimeBeginPeriod(1) == 0; } catch { }

        try
        {
            long next = 0;
            using var gameProc = Process.GetProcessById(pid);
            while (true)
            {
                // The game can be closed and relaunched while this reader keeps
                // running. The ClrMD session then belongs to a dead process, every
                // field reads back null, and the tool looks "broken" until it is
                // restarted by hand. Exit with a distinct code instead, so the client
                // respawns us and we re-attach to the new instance.
                try
                {
                    if (gameProc.HasExited) throw new InvalidOperationException("exited");
                }
                catch
                {
                    Console.Error.WriteLine("game process is gone; exiting so the client can re-attach");
                    return 5;
                }

                try
                {
                    sb.Clear();
                    reader.SnapshotInto(sb, sw.ElapsedMilliseconds);
                    sb.Append('\n');
                    var bytes = Encoding.UTF8.GetBytes(sb.ToString());
                    stdout.Write(bytes, 0, bytes.Length);
                    stdout.Flush();
                }
                catch (Exception e)
                {
                    Console.WriteLine($"{{\"error\":\"{e.GetType().Name}\"}}");
                }

                // Pace on an absolute schedule so sleep overshoot does not accumulate.
                // 60 Hz is only needed while a minigame is up or the rod is charging;
                // idle polling at 30 Hz halves the cost and still catches a bite edge
                // well inside its ~0.8 s window.
                bool fast = reader.WantFast;
                bool fastest = reader.Charging || reader.InMinigame;
                next += fast ? (fastest ? ChargeFrameMs : FrameMs) : IdleFrameMs;
                long now = sw.ElapsedMilliseconds;
                int wait = (int)(next - now);
                if (fast)
                {
                    if (wait > 1) Thread.Sleep(wait - 1);
                    while (sw.ElapsedMilliseconds < next) Thread.SpinWait(50);
                }
                else
                {
                    // Idle: never spin. Jitter here is irrelevant, and spinning for the
                    // last millisecond of every idle frame was pure waste.
                    if (wait > 0) Thread.Sleep(wait);
                    if (sw.ElapsedMilliseconds > next + 200) next = sw.ElapsedMilliseconds;
                }
            }
        }
        finally
        {
            if (timerRaised) TimeEndPeriod(1);
        }
    }

    const int FrameMs = 16;
    const int IdleFrameMs = 33;

    // The perfect-cast window is about 10 ms wide (the game wants >0.99 and the bar
    // bounces the instant it touches 1.0). At 60 Hz a sample can straddle it entirely,
    // so the charge is sampled at ~125 Hz -- only for the ~1 s of the charge.
    const int ChargeFrameMs = 8;

    [System.Runtime.InteropServices.DllImport("winmm.dll")]
    static extern uint timeBeginPeriod(uint period);
    [System.Runtime.InteropServices.DllImport("winmm.dll")]
    static extern uint timeEndPeriod(uint period);

    static uint TimeBeginPeriod(uint p) => timeBeginPeriod(p);
    static uint TimeEndPeriod(uint p) => timeEndPeriod(p);

    static string? FindDac(int pid, string clrVersion)
    {
        string? dir = null;
        try { dir = System.IO.Path.GetDirectoryName(Process.GetProcessById(pid).MainModule?.FileName); }
        catch { }
        if (string.IsNullOrEmpty(dir) || !System.IO.Directory.Exists(dir)) return null;
        var match = System.IO.Directory.GetFiles(dir, "mscordaccore_*.dll")
            .FirstOrDefault(f => f.Contains(clrVersion));
        if (match != null) return match;
        var generic = System.IO.Path.Combine(dir, "mscordaccore.dll");
        return System.IO.File.Exists(generic) ? generic : null;
    }
}

/// <summary>Resolves the two object paths we need, once, then polls cheaply.</summary>
sealed class FishingReader
{
    readonly ClrRuntime _rt;
    readonly ClrHeap _heap;
    readonly ClrAppDomain _domain;
    ClrStaticField? _activeMenuField;
    ClrStaticField? _playerField;
    bool _resolved;

    // Cached field descriptors: field lookups are string searches, so they are
    // resolved once per type rather than every frame.
    readonly System.Collections.Generic.Dictionary<string, ClrInstanceField?> _meta =
        new System.Collections.Generic.Dictionary<string, ClrInstanceField?>();

    // Slow-moving values are cached: the bar height is fixed for a minigame, the rod
    // profile is fixed per equipped rod, and stamina/inventory only change on a cast
    // or a catch. Walking the inventory chain is ~70 reads, so doing it at 60 Hz was
    // pure waste.
    const int SlowMs = 300;
    long _nextSlow;
    long _nextCap;
    bool _wasPulling;
    bool _lastCharging;
    bool _wasInMini;
    long _nextInvRetry;
    long _nextInvFallback;
    int _invRetriesLeft;
    int _cUsed = -1, _cCap = -1, _cMaxItems = -1, _cFromCount = -1;
    double _cStamina = -1, _cStaminaMax = -1, _cLevel = -1;
    ulong _cBarAddr;
    int _cBarH = -1;
    ulong _cRodAddr;
    int _cRodLevel = -1;
    bool _cEfficient;
    string _cEnchJson = "[]";

    // "One-click fishing" (EideeEasyFishing) support. Its own config.json states
    // exactly what it automates -- auto hook, skip minigame, always max cast power --
    // and the controller must not fight it. Re-read periodically because the mod
    // reloads its config live on F5.
    string? _gameDir;
    long _nextModsCheck;
    string? _modsJson;

    public void SetGameDir(string? dir) => _gameDir = dir;

    public FishingReader(ClrRuntime rt, ClrHeap heap)
    {
        _rt = rt;
        _heap = heap;
        _domain = rt.AppDomains.FirstOrDefault()
            ?? throw new InvalidOperationException("no ClrAppDomain available");
    }

    public void Resolve()
    {
        var game1 = _heap.GetTypeByName("StardewValley.Game1");
        if (game1 == null) throw new InvalidOperationException("Game1 not found");
        _activeMenuField = game1.StaticFields.FirstOrDefault(f => f.Name == "_activeClickableMenu");
        _playerField = game1.StaticFields.FirstOrDefault(f => f.Name == "_player");
        _resolved = true;
    }

    ClrInstanceField? Field(string typeName, string fieldName)
    {
        var key = typeName + "|" + fieldName;
        if (_meta.TryGetValue(key, out var cached)) return cached;
        var t = _heap.GetTypeByName(typeName);
        var f = t?.Fields.FirstOrDefault(x => x.Name == fieldName);
        _meta[key] = f;
        return f;
    }

    ClrInstanceField? Field(ClrType? t, string fieldName)
    {
        if (t == null) { return null; }
        var key = t.Name + "|" + fieldName;
        if (_meta.TryGetValue(key, out var cached)) return cached;
        var f = t.Fields.FirstOrDefault(x => x.Name == fieldName);
        _meta[key] = f;
        return f;
    }

    static double F(ClrObject obj, ClrInstanceField? f, double fallback)
    {
        if (f == null || obj.IsNull) return fallback;
        // Read by the field's ACTUAL type. These are System.Single (float); reading
        // them as double produced denormal garbage like 5.6e-315, which silently drove
        // the minigame controller with nonsense positions.
        return f.Type?.Name switch
        {
            "System.Single" => f.Read<float>(obj.Address, false),
            "System.Double" => f.Read<double>(obj.Address, false),
            "System.Int32" => f.Read<int>(obj.Address, false),
            _ => fallback,
        };
    }

    static bool B(ClrObject obj, ClrInstanceField? f)
        => f != null && !obj.IsNull && f.Read<bool>(obj.Address, false);

    /// <summary>Read how many inventory slots are free. Returns (-1, -1) if unknown.
    ///
    /// The chain is long because the game's inventory is a netcode structure:
    /// Farmer.netItems (NetRef) -> .value Inventory
    ///   -> .Items (NetObjectList) -> .array (NetRef) -> .value (NetArray)
    ///     -> .elements (List&lt;NetRef&lt;Item&gt;&gt;) -> _items[] -> each .value
    /// A slot is empty when that final Item reference is null.
    /// </summary>
    public (int used, int capacity, int maxItems, int fromCount) InventorySlots()
    {
        try
        {
            var player = _playerField!.ReadObject(_domain);
            if (player.IsNull || player.Type == null) return (-1, -1, -1, -1);

            ClrObject Deref(ClrObject owner, string fieldName)
            {
                var f = Field(owner.Type, fieldName);
                if (f == null || owner.IsNull) return default;
                return f.ReadObject(owner.Address, false);
            }

            var netItems = Deref(player, "netItems");
            var inventory = Deref(netItems, "value");
            var items = Deref(inventory, "Items");
            if (items.IsNull || items.Type == null) return (-1, -1, -1, -1);

            // NetList.count (a NetInt) is the slot count the list currently holds.
            // Farmer.maxItems (also a NetInt) is the authoritative capacity from the
            // backpack upgrade level: 12 / 24 / 36. Read both and prefer maxItems, so
            // a character with a small backpack is handled without any hardcoding.
            int fromCount = -1;
            var countF = Field(items.Type, "count");
            if (countF != null)
            {
                var netInt = countF.ReadObject(items.Address, false);
                if (!netInt.IsNull && netInt.Type != null)
                {
                    var vf = Field(netInt.Type, "value");
                    if (vf != null) fromCount = vf.Read<int>(netInt.Address, false);
                }
            }

            // Capacity is NOT re-read here: it only changes when the backpack is
            // upgraded, so it has its own slow path (InventoryCapacity). Only the
            // occupancy walk below is inherently per-item.
            int capacity = _cCap > 0 ? _cCap : fromCount;
            if (capacity <= 0) return (-1, -1, -1, -1);

            var arrayRef = Deref(items, "array");
            var netArray = Deref(arrayRef, "value");
            var elements = Deref(netArray, "elements");
            if (elements.IsNull || elements.Type == null) return (-1, -1, -1, -1);

            var itemsF = Field(elements.Type, "_items");
            if (itemsF == null) return (-1, -1, -1, -1);
            var backing = itemsF.ReadObject(elements.Address, false);
            if (backing.IsNull || backing.Type == null || !backing.Type.IsArray) return (-1, -1, -1, -1);
            var slots = backing.AsArray();

            int used = 0;
            int limit = Math.Min(capacity, slots.Length);
            for (int i = 0; i < limit; i++)
            {
                var slotRef = slots.GetObjectValue(i);
                if (slotRef.IsNull) continue;
                var slotValue = Deref(slotRef, "value");
                if (!slotValue.IsNull) used++;
            }
            return (used, capacity, _cCap, fromCount);
        }
        catch
        {
            return (-1, -1, -1, -1);
        }
    }

    /// <summary>Backpack capacity (12/24/36). Two reads; changes only when upgraded.</summary>
    public int InventoryCapacity()
    {
        try
        {
            var player = _playerField!.ReadObject(_domain);
            if (player.IsNull || player.Type == null) return -1;
            var maxF = Field(player.Type, "maxItems");
            if (maxF == null) return -1;
            var netMax = maxF.ReadObject(player.Address, false);
            if (netMax.IsNull || netMax.Type == null) return -1;
            return (int)F(netMax, Field(netMax.Type, "value"), -1);
        }
        catch
        {
            return -1;
        }
    }

    /// <summary>Elements of a NetList&lt;T, NetRef&lt;T&gt;&gt; as objects (best effort).</summary>
    private List<ClrObject> NetListElements(ClrObject list)
    {
        var result = new List<ClrObject>();
        try
        {
            var arrayRef = DerefField(list, "array");
            var netArray = DerefField(arrayRef, "value");
            var elements = DerefField(netArray, "elements");
            if (elements.IsNull || elements.Type == null) return result;
            var itemsF = elements.Type.Fields.FirstOrDefault(f => f.Name == "_items");
            var sizeF = elements.Type.Fields.FirstOrDefault(f => f.Name == "_size");
            if (itemsF == null || sizeF == null) return result;
            int size = sizeF.Read<int>(elements.Address, false);
            var backing = itemsF.ReadObject(elements.Address, false);
            if (backing.IsNull || backing.Type == null || !backing.Type.IsArray) return result;
            var arr = backing.AsArray();
            for (int i = 0; i < Math.Min(size, arr.Length); i++)
            {
                var refObj = arr.GetObjectValue(i);
                if (refObj.IsNull) continue;
                var value = DerefField(refObj, "value");
                if (!value.IsNull) result.Add(value);
            }
        }
        catch { }
        return result;
    }

    static ClrObject DerefField(ClrObject owner, string fieldName)
    {
        if (owner.IsNull || owner.Type == null) return default;
        var f = owner.Type.Fields.FirstOrDefault(x => x.Name == fieldName);
        if (f == null) return default;
        try { return f.ReadObject(owner.Address, false); } catch { return default; }
    }

    public string Snapshot() { var sb = new StringBuilder(); SnapshotInto(sb, 0); return sb.ToString(); }

    /// <summary>True when the caller should pace at 60 Hz (minigame / charging).</summary>
    public int GamePid { get; init; }
    public bool WantFast { get; private set; }

    /// <summary>Charging the cast: the perfect window is ~10 ms, so sample at 125 Hz.</summary>
    public bool Charging { get; private set; }

    /// <summary>Minigame active: every tick the fish darts, so fresher samples matter.</summary>
    public bool InMinigame { get; private set; }

    public void SnapshotInto(StringBuilder sb, long t)
    {
        if (!_resolved) Resolve();
        var inv = CultureInfo.InvariantCulture;

        var menu = _activeMenuField!.ReadObject(_domain);
        var player = _playerField!.ReadObject(_domain);
        var menuType = menu.IsNull ? null : menu.Type?.Name;

        sb.Append("{\"t\":").Append(t).Append(",\"pid\":").Append(GamePid);

        // --- minigame ---
        if (menuType == Program_BobberBar)
        {
            var bt = menu.Type!;
            double barPos = F(menu, Field(bt, "bobberBarPos"), double.NaN);
            double fishPos = F(menu, Field(bt, "bobberPosition"), double.NaN);
            double progress = F(menu, Field(bt, "distanceFromCatching"), double.NaN);
            double treasurePos = F(menu, Field(bt, "treasurePosition"), -1);
            double difficulty = F(menu, Field(bt, "difficulty"), -1);
            if (menu.Address != _cBarAddr)
            {
                _cBarAddr = menu.Address;
                var barHf = Field(bt, "bobberBarHeight");
                _cBarH = barHf == null ? 0 : barHf.Read<int>(menu.Address, false);
            }
            int barH = _cBarH < 0 ? 0 : _cBarH;
            sb.Append(",\"mini\":{");
            sb.Append("\"barPos\":").Append(Num(barPos, inv));
            sb.Append(",\"barH\":").Append(barH);
            sb.Append(",\"fishPos\":").Append(Num(fishPos, inv));
            sb.Append(",\"progress\":").Append(Num(progress, inv));
            // Exact physics. Deriving velocity from position differences is noisy and a
            // tick late; the game already stores it, and bobberTargetPosition plus
            // floaterSinkerAcceleration are what make hard fish predictable at all.
            sb.Append(",\"barSpeed\":").Append(Num(F(menu, Field(bt, "bobberBarSpeed"), 0), inv));
            sb.Append(",\"fishSpeed\":").Append(Num(F(menu, Field(bt, "bobberSpeed"), 0), inv));
            sb.Append(",\"fishTarget\":").Append(Num(F(menu, Field(bt, "bobberTargetPosition"), -1), inv));
            sb.Append(",\"fishSink\":").Append(Num(F(menu, Field(bt, "floaterSinkerAcceleration"), 0), inv));
            sb.Append(",\"motion\":").Append((int)F(menu, Field(bt, "motionType"), -1));
            sb.Append(",\"held\":").Append(B(menu, Field(bt, "buttonPressed")) ? "true" : "false");
            sb.Append(",\"inBar\":").Append(B(menu, Field(bt, "bobberInBar")) ? "true" : "false");
            sb.Append(",\"perfect\":").Append(B(menu, Field(bt, "perfect")) ? "true" : "false");
            sb.Append(",\"treasure\":").Append(B(menu, Field(bt, "treasure")) ? "true" : "false");
            sb.Append(",\"treasurePos\":").Append(Num(treasurePos, inv));
            sb.Append(",\"difficulty\":").Append(Num(difficulty, inv));
            sb.Append('}');
        }
        else
        {
            sb.Append(",\"mini\":null");
        }

        sb.Append(",\"menu\":\"").Append(menuType ?? "").Append('"');

        // --- slow-moving profile: player stamina/level + inventory ---
        // Refreshed every SlowMs. A cast changes stamina, a catch changes the bag, so
        // 60 Hz was pure waste; walking the inventory chain alone is ~70 reads.
        if (t >= _nextSlow)
        {
            _nextSlow = t + SlowMs;
            if (!player.IsNull && player.Type != null)
            {
                _cStamina = -1; _cStaminaMax = -1; _cLevel = -1;
                var stamF = Field(player.Type, "netStamina");
                if (stamF != null)
                {
                    var netStam = stamF.ReadObject(player.Address, false);
                    if (!netStam.IsNull && netStam.Type != null)
                        _cStamina = F(netStam, Field(netStam.Type, "value"), -1);
                }
                var maxF = Field(player.Type, "maxStamina");
                if (maxF != null)
                {
                    var netMax = maxF.ReadObject(player.Address, false);
                    if (!netMax.IsNull && netMax.Type != null)
                        _cStaminaMax = F(netMax, Field(netMax.Type, "value"), -1);
                }
                var lvlF = Field(player.Type, "fishingLevel");
                if (lvlF != null)
                {
                    var netLvl = lvlF.ReadObject(player.Address, false);
                    if (!netLvl.IsNull && netLvl.Type != null)
                        _cLevel = F(netLvl, Field(netLvl.Type, "value"), -1);
                }
            }
            if (_cCap <= 0 || t >= _nextCap)
            {
                _nextCap = t + 10_000;      // backpack capacity: changes only on upgrade
                var cap = InventoryCapacity();
                if (cap > 0) _cCap = cap;
            }
        }

        if (_cStamina >= 0 || _cLevel >= 0)
        {
            sb.Append(",\"player\":{\"stamina\":").Append(Num(_cStamina, inv))
              .Append(",\"maxStamina\":").Append(Num(_cStaminaMax, inv))
              .Append(",\"fishingLevel\":").Append(Num(_cLevel, inv)).Append('}');
        }

        // --- rod ---
        bool pullingNow = false;
        var inMiniNow = menuType == Program_BobberBar;
        if (!player.IsNull && player.Type != null)
        {
            var toolF = Field(player.Type, "_lastEquippedTool");
            var tool = toolF == null ? default : toolF.ReadObject(player.Address, false);
            if (!tool.IsNull && tool.Type?.Name == Program_FishingRod)
            {
                var rt2 = tool.Type!;
                sb.Append(",\"rod\":{");
                // isFishing is the master "a line is out" state; without it the bot
                // cannot tell "waiting for a bite" from "standing there idle", and it
                // will either never recast or cast on top of an existing line.
                sb.Append("\"fishing\":").Append(B(tool, Field(rt2, "isFishing")) ? "true" : "false");
                pullingNow = B(tool, Field(rt2, "pullingOutOfWater"));
                bool chargingNow = B(tool, Field(rt2, "isTimingCast"));
                _lastCharging = chargingNow;
                sb.Append(",\"pulling\":").Append(pullingNow ? "true" : "false");
                // castingPower: 0..1 charge while the button is held. The bar bounces
                // back once it hits 1.0, so releasing needs to be driven by this value,
                // not by a fixed delay.
                sb.Append(",\"power\":").Append(Num(F(tool, Field(rt2, "castingPower"), -1.0), inv));
                sb.Append(",\"hit\":").Append(B(tool, Field(rt2, "hit")) ? "true" : "false");
                sb.Append(",\"nibbling\":").Append(B(tool, Field(rt2, "isNibbling")) ? "true" : "false");
                sb.Append(",\"casting\":").Append(B(tool, Field(rt2, "isCasting")) ? "true" : "false");
                sb.Append(",\"inAir\":").Append(B(tool, Field(rt2, "castedButBobberStillInAir")) ? "true" : "false");
                sb.Append(",\"reeling\":").Append(B(tool, Field(rt2, "isReeling")) ? "true" : "false");
                sb.Append(",\"done\":").Append(B(tool, Field(rt2, "doneWithAnimation")) ? "true" : "false");
                sb.Append(",\"caught\":").Append(B(tool, Field(rt2, "fishCaught")) ? "true" : "false");

                // Rod profile (upgrade level / enchantments) is constant for a given rod
                // object, so cache it by address instead of walking the NetList every
                // frame. Efficient matters: it makes casting cost no stamina at all.
                if (tool.Address != _cRodAddr)
                {
                    _cRodAddr = tool.Address;
                    _cRodLevel = -1;
                    _cEfficient = false;
                    _cEnchJson = "[]";
                    var lvlF = Field(rt2, "upgradeLevel");
                    if (lvlF != null)
                    {
                        var netLvl = lvlF.ReadObject(tool.Address, false);
                        if (!netLvl.IsNull && netLvl.Type != null)
                            _cRodLevel = (int)F(netLvl, Field(netLvl.Type, "value"), -1);
                    }
                    var names = new List<string>();
                    foreach (var e in NetListElements(DerefField(tool, "enchantments")))
                    {
                        var name = e.Type?.Name ?? "";
                        names.Add("\"" + name + "\"");
                        if (name.IndexOf("Efficient", StringComparison.OrdinalIgnoreCase) >= 0)
                            _cEfficient = true;
                    }
                    _cEnchJson = "[" + string.Join(",", names) + "]";
                }
                sb.Append(",\"rodLevel\":").Append(_cRodLevel);
                sb.Append(",\"efficient\":").Append(_cEfficient ? "true" : "false");
                sb.Append(",\"enchantments\":").Append(_cEnchJson);
                sb.Append('}');
            }
            else
            {
                sb.Append(",\"rod\":null");
                _lastCharging = false;
            }
        }
        else
        {
            sb.Append(",\"rod\":null");
            _lastCharging = false;
        }

        Charging = _lastCharging;
        InMinigame = inMiniNow;
        WantFast = inMiniNow || _lastCharging;

        // --- inventory occupancy: event-driven ---
        // The bag changes exactly when a catch is committed: the game adds the item
        // when the caught-fish display is dismissed (pulling true->false) or when a
        // minigame closes. Refresh on those edges -- with a few retries because the
        // item lands a moment after the display closes -- plus a slow safety net for
        // pickups that happen outside fishing. No per-frame polling.
        bool catchEdge = (_wasPulling && !pullingNow) || (_wasInMini && !inMiniNow);
        _wasPulling = pullingNow;
        _wasInMini = inMiniNow;
        if (catchEdge)
        {
            _invRetriesLeft = 3;
            _nextInvRetry = t;
        }

        bool wantFast = _invRetriesLeft > 0 && t >= _nextInvRetry;
        bool wantSlow = t >= _nextInvFallback;
        if (_cCap > 0 && (wantFast || wantSlow))
        {
            if (wantSlow) _nextInvFallback = t + 5000;
            if (wantFast)
            {
                _invRetriesLeft--;
                _nextInvRetry = t + 200;
            }
            (_cUsed, _, _cMaxItems, _cFromCount) = InventorySlots();
        }

        sb.Append(",\"inv\":");
        if (_cCap <= 0)
        {
            sb.Append("null");
        }
        else
        {
            sb.Append("{\"used\":").Append(_cUsed).Append(",\"cap\":").Append(_cCap)
              .Append(",\"free\":").Append(_cCap - _cUsed)
              .Append(",\"maxItems\":").Append(_cMaxItems)
              .Append(",\"listCount\":").Append(_cFromCount).Append('}');
        }

        // --- automation mods ---
        // Must come BEFORE the closing brace below. Null when the mod is absent.
        sb.Append(",\"mods\":").Append(ModsFlags(t));

        sb.Append('}');
    }

    /// <summary>
    /// Flags of the one-click fishing mod, as a JSON object, or "null" when it is not
    /// installed. Cached for a couple of seconds: the file only changes when the player
    /// edits its config.
    /// </summary>
    string ModsFlags(long t)
    {
        if (_gameDir == null) return "null";
        if (t < _nextModsCheck) return _modsJson ?? "null";
        _nextModsCheck = t + 2000;

        try
        {
            string cfg = System.IO.Path.Combine(_gameDir, "Mods", "EideeEasyFishing", "config.json");
            if (!System.IO.File.Exists(cfg))
            {
                _modsJson = null;
                return "null";
            }

            using var doc = System.Text.Json.JsonDocument.Parse(System.IO.File.ReadAllText(cfg));
            var root = doc.RootElement;

            bool Flag(string name, bool fallback)
            {
                if (!root.TryGetProperty(name, out var v)) return fallback;
                return v.ValueKind switch
                {
                    System.Text.Json.JsonValueKind.True => true,
                    System.Text.Json.JsonValueKind.False => false,
                    _ => fallback,
                };
            }

            bool autoHook = Flag("HitAutomatically", false);
            bool skipMini = Flag("SkipMinigame", false);
            bool maxPower = Flag("AlwaysMaxCastPower", false);
            bool biteFaster = Flag("BiteFaster", false);

            _modsJson = "{\"oneclick\":true"
                      + ",\"autoHook\":" + (autoHook ? "true" : "false")
                      + ",\"skipMinigame\":" + (skipMini ? "true" : "false")
                      + ",\"maxPower\":" + (maxPower ? "true" : "false")
                      + ",\"biteFaster\":" + (biteFaster ? "true" : "false")
                      + "}";
        }
        catch
        {
            _modsJson = "null";
        }
        return _modsJson ?? "null";
    }

    static string Num(double v, CultureInfo inv)
        => double.IsNaN(v) ? "null" : v.ToString("R", inv);

    const string Program_BobberBar = "StardewValley.Menus.BobberBar";
    const string Program_FishingRod = "StardewValley.Tools.FishingRod";
}