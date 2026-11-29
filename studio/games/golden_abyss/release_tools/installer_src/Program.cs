// Uncharted: Golden Abyss — український патч для Project Nativ.
// Кінцевий інсталятор релізу: сам знаходить gamedata.bin у бібліотеці Nativ,
// перевіряє SHA-256, робить резервну копію, накладає дельту GAUAPCH1 і вміє відкотити.
// Формат дельти — той самий, що пише games/golden_abyss/ga_nativ_delta.py.

using System.Buffers.Binary;
using System.IO.Compression;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;

namespace GaUaInstaller;

sealed record PatchInfo(string BaseSha, long BaseBytes, string PatchedSha, long PatchedBytes,
                        string Version, int? Translated, int? BspCount, long DataStart);

enum State { Installed, Clean, CleanBackup, Incompatible }

sealed record Candidate(string Target, State State, string? CleanSource, string Note);

static class Delta
{
    static readonly byte[] Magic = "GAUAPCH1"u8.ToArray();
    public const int MaxChunk = 1024 * 1024;

    public static PatchInfo ReadInfo(string path)
    {
        using var f = File.OpenRead(path);
        Span<byte> head = stackalloc byte[12];
        f.ReadExactly(head);
        if (!head[..8].SequenceEqual(Magic)) throw new InvalidDataException("Невідомий формат патча (очікується GAUAPCH1).");
        uint size = BinaryPrimitives.ReadUInt32BigEndian(head[8..]);
        if (size < 10 || size > 16384) throw new InvalidDataException("Пошкоджений заголовок патча.");
        var json = new byte[size];
        f.ReadExactly(json);
        using var doc = JsonDocument.Parse(json);
        var r = doc.RootElement;
        if (Str(r, "format") != "GA_NATIV_DELTA_V1" || Str(r, "game_file") != "gamedata.bin")
            throw new InvalidDataException("Патч не для Uncharted: Golden Abyss / gamedata.bin.");
        string baseSha = Hex(Str(r, "base_sha256")), patchedSha = Hex(Str(r, "patched_sha256"));
        long baseBytes = Long(r, "base_bytes"), patchedBytes = Long(r, "patched_bytes");
        // ga_nativ_delta.py кладе версію та статистику в "localization"; старі патчі — у корінь.
        var loc = r.TryGetProperty("localization", out var l) && l.ValueKind == JsonValueKind.Object ? l : r;
        return new PatchInfo(baseSha, baseBytes, patchedSha, patchedBytes,
            Str(loc, "version") ?? Str(r, "version") ?? "—", Int(loc, "translated"), Int(loc, "bsp_count"), 12 + size);
    }

    static string? Str(JsonElement r, string k) =>
        r.TryGetProperty(k, out var v) && v.ValueKind == JsonValueKind.String ? v.GetString() : null;
    static int? Int(JsonElement r, string k) =>
        r.TryGetProperty(k, out var v) && v.ValueKind == JsonValueKind.Number && v.TryGetInt32(out var i) ? i : null;
    static long Long(JsonElement r, string k)
    {
        if (r.TryGetProperty(k, out var v) && v.ValueKind == JsonValueKind.Number && v.TryGetInt64(out var i) && i > 0) return i;
        throw new InvalidDataException("Некоректний розмір у маніфесті патча: " + k);
    }
    static string Hex(string? s)
    {
        if (s is null || s.Length != 64 || s.Any(c => !Uri.IsHexDigit(c) || char.IsUpper(c)))
            throw new InvalidDataException("Некоректна SHA-256 у маніфесті патча.");
        return s;
    }

    /// Будує НОВИЙ файл destination із clean + patch. Перевіряє розмір і SHA-256 результату.
    public static void Apply(string clean, string patch, string destination, PatchInfo info, Action<long> progress)
    {
        var buf = new byte[MaxChunk];
        var cbuf = new byte[MaxChunk + 1024];
        long written = 0;
        try
        {
            using (var bs = new FileStream(clean, FileMode.Open, FileAccess.Read, FileShare.Read, 1 << 20))
            using (var ps = new FileStream(patch, FileMode.Open, FileAccess.Read, FileShare.Read, 1 << 20))
            using (var output = new FileStream(destination, FileMode.CreateNew, FileAccess.Write, FileShare.None, 1 << 20))
            using (var sha = IncrementalHash.CreateHash(HashAlgorithmName.SHA256))
            {
                if (bs.Length != info.BaseBytes) throw new InvalidDataException("Розмір вихідного gamedata.bin не збігається з базою патча.");
                ps.Position = info.DataStart;
                Span<byte> args = stackalloc byte[12];
                while (true)
                {
                    int op = ps.ReadByte();
                    if (op < 0) break;
                    int length;
                    if (op == 'C')
                    {
                        ps.ReadExactly(args[..12]);
                        ulong offset = BinaryPrimitives.ReadUInt64BigEndian(args);
                        uint len = BinaryPrimitives.ReadUInt32BigEndian(args[8..]);
                        if (len == 0 || len > MaxChunk || offset + len > (ulong)info.BaseBytes)
                            throw new InvalidDataException("Недопустимий діапазон копіювання в патчі.");
                        bs.Position = (long)offset;
                        bs.ReadExactly(buf, 0, (int)len);
                        length = (int)len;
                    }
                    else if (op == 'A')
                    {
                        ps.ReadExactly(args[..8]);
                        uint expected = BinaryPrimitives.ReadUInt32BigEndian(args);
                        uint csize = BinaryPrimitives.ReadUInt32BigEndian(args[4..]);
                        if (expected == 0 || expected > MaxChunk || csize == 0 || csize > MaxChunk + 1024)
                            throw new InvalidDataException("Завеликий або недопустимий блок у патчі.");
                        ps.ReadExactly(cbuf, 0, (int)csize);
                        using var z = new ZLibStream(new MemoryStream(cbuf, 0, (int)csize, false), CompressionMode.Decompress);
                        z.ReadExactly(buf, 0, (int)expected);
                        if (z.ReadByte() != -1) throw new InvalidDataException("Пошкоджений блок ZLIB у патчі.");
                        length = (int)expected;
                    }
                    else throw new InvalidDataException($"Невідома команда в патчі: 0x{op:X2}");
                    written += length;
                    if (written > info.PatchedBytes) throw new InvalidDataException("Патч створює більший файл, ніж заявлено.");
                    sha.AppendData(buf, 0, length);
                    output.Write(buf, 0, length);
                    progress(written);
                }
                output.Flush(true);
                if (written != info.PatchedBytes || Convert.ToHexStringLower(sha.GetHashAndReset()) != info.PatchedSha)
                    throw new InvalidDataException("Отриманий gamedata.bin не збігся з еталоном (SHA-256). Нічого не змінено.");
            }
        }
        catch
        {
            try { File.Delete(destination); } catch { }
            throw;
        }
    }
}

static class Program
{
    const string Title = "PCSA00029";
    const string PatchName = "Golden_Abyss_UA_Nativ.gapatch";
    const string StateName = "GA_UA_INSTALL_STATE.json";
    static bool AutoYes, NoPause;
    static readonly Dictionary<string, string> HashCache = new(StringComparer.OrdinalIgnoreCase);

    static int Main(string[] argv)
    {
        try { Console.OutputEncoding = Encoding.UTF8; Console.InputEncoding = Encoding.UTF8; } catch { }
        string? target = null; bool restore = false; var roots = new List<string>();
        for (int i = 0; i < argv.Length; i++)
        {
            switch (argv[i])
            {
                case "--restore": restore = true; break;
                case "--yes": AutoYes = true; break;
                case "--no-pause": NoPause = true; break;
                case "--target" when i + 1 < argv.Length: target = argv[++i]; break;
                case "--search-root" when i + 1 < argv.Length: roots.Add(argv[++i]); break;
                case "--help": case "-h": case "/?":
                    Console.WriteLine("GA_UA_Installer [--target gamedata.bin] [--restore] [--yes] [--search-root ТЕКА] [--no-pause]");
                    return 0;
                default:
                    if (!argv[i].StartsWith("--") && File.Exists(argv[i])) target = argv[i]; // перетягнули файл на exe
                    break;
            }
        }
        int code;
        try { code = Run(target, restore, roots); }
        catch (Exception ex)
        {
            Error("Помилка: " + ex.Message);
            Console.WriteLine("Гру не змінено, якщо вище не сказано інше.");
            code = 2;
        }
        Pause();
        return code;
    }

    static int Run(string? target, bool restore, List<string> roots)
    {
        Header("UNCHARTED: GOLDEN ABYSS — УКРАЇНСЬКА ЛОКАЛІЗАЦІЯ ДЛЯ PROJECT NATIV");
        string patch = Path.Combine(AppContext.BaseDirectory, PatchName);
        if (!File.Exists(patch)) throw new FileNotFoundException("Поруч з інсталятором немає файлу " + PatchName + ". Розпакуйте ZIP повністю.");
        var info = Delta.ReadInfo(patch);
        Console.WriteLine($"Версія перекладу: {info.Version}" +
            (info.Translated is int t ? $" · {t} перекладених рядків" : "") +
            (info.BspCount is int b ? $" · {b} BSP" : ""));
        Console.WriteLine("Перед початком закрийте гру та Project Nativ.\n");

        var targets = new List<string>();
        if (target != null) targets.Add(Path.GetFullPath(target));
        else
        {
            Console.WriteLine("Шукаю гру в бібліотеці Project Nativ…");
            targets.AddRange(FindGamedata(roots));
        }
        while (targets.Count == 0)
        {
            Warn("gamedata.bin автоматично не знайдено.");
            Console.WriteLine($"Зазвичай він тут: %LOCALAPPDATA%\\ProjectNativ\\Nativ\\library\\decrypted\\{Title}\\app0\\gamedata.bin");
            string? manual = Ask("Перетягніть gamedata.bin у це вікно (або вставте шлях) і натисніть Enter. Порожньо — вихід: ");
            if (string.IsNullOrWhiteSpace(manual)) return 1;
            manual = manual.Trim().Trim('"', '\'');
            if (File.Exists(manual)) targets.Add(Path.GetFullPath(manual)); else Warn("Такого файлу немає: " + manual);
        }

        var candidates = targets.Select(p => Classify(p, info)).ToList();
        Candidate chosen;
        if (candidates.Count == 1) chosen = candidates[0];
        else
        {
            Console.WriteLine("Знайдено кілька копій гри:");
            for (int i = 0; i < candidates.Count; i++) Console.WriteLine($"  {i + 1}) {candidates[i].Target}\n     {candidates[i].Note}");
            chosen = candidates[ChooseIndex(candidates.Count)];
        }
        Console.WriteLine($"\nФайл гри: {chosen.Target}\nСтан: {chosen.Note}\n");

        if (restore) return Restore(chosen, info);
        switch (chosen.State)
        {
            case State.Installed:
                Ok("Українізатор цієї версії вже встановлено.");
                Console.WriteLine("  1 — Відкотити до оригінальної гри\n  0 — Вийти нічого не змінюючи");
                return AskKey("Ваш вибір: ", "01") == '1' ? Restore(chosen, info) : 0;
            case State.Clean:
                if (!Confirm("Встановити українізатор? Оригінал буде збережено поруч як резервну копію.")) return 1;
                return Install(chosen, info, patch);
            case State.CleanBackup:
                Console.WriteLine("Поточний gamedata.bin — інша версія (найімовірніше, попередній українізатор).");
                Console.WriteLine("Знайдено чисту оригінальну копію: " + chosen.CleanSource);
                if (!Confirm("Зібрати нову версію з оригінальної копії? Поточний файл збережу як .bak.")) return 1;
                return Install(chosen, info, patch);
            default:
                Error("Цей gamedata.bin не підходить: інша версія гри або вже змінена копія, а чистого оригіналу поруч немає.");
                Console.WriteLine("Потрібна оригінальна (не модифікована) гра тієї самої версії, що й у автора перекладу.");
                Console.WriteLine($"Очікуваний SHA-256 оригіналу: {info.BaseSha} ({info.BaseBytes:N0} байт)");
                return 3;
        }
    }

    // ------------------------------------------------------------------ пошук

    static IEnumerable<string> FindGamedata(List<string> extraRoots)
    {
        var roots = new List<string>(extraRoots);
        foreach (var env in new[] { "NATIV_LIBRARY", "ATIV_DUMP" })
        {
            var v = Environment.GetEnvironmentVariable(env);
            if (!string.IsNullOrWhiteSpace(v)) roots.Add(v.Trim());
        }
        var local = Environment.GetEnvironmentVariable("LOCALAPPDATA");
        if (string.IsNullOrWhiteSpace(local))
            local = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.UserProfile), "AppData", "Local");
        roots.Add(Path.Combine(local, "ProjectNativ", "Nativ", "library"));
        roots.Add(AppContext.BaseDirectory);

        // Nativ робить recomp\fs\app0 посиланням (junction) на decrypted\<title>\app0, тож той самий файл
        // трапляється двічі: зводимо кожен шлях до справжнього і лишаємо один.
        var seen = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        var found = new List<string>();
        var opts = new EnumerationOptions { RecurseSubdirectories = true, IgnoreInaccessible = true, MatchCasing = MatchCasing.CaseInsensitive, MaxRecursionDepth = 8 };
        foreach (var root in roots)
        {
            foreach (var dir in new[] { Path.Combine(root, "decrypted", Title), Path.Combine(root, Title), root })
            {
                if (!Directory.Exists(dir)) continue;
                IEnumerable<string> files;
                try { files = Directory.EnumerateFiles(dir, "gamedata.bin", opts).ToList(); } catch { continue; }
                foreach (var f in files)
                {
                    var real = RealPath(f);
                    if (real != null && !IsLink(real) && seen.Add(real)) found.Add(real);
                }
                break; // найточніша наявна тека цього кореня
            }
        }
        // Якщо це справді окремі копії, гра читає ту, що в recomp\fs\app0 (runtime/core/io.c: <RECOMP_FS>/app0).
        var runtime = found.Where(p => p.Replace('/', '\\').Contains(@"\recomp\fs\app0\", StringComparison.OrdinalIgnoreCase)).ToList();
        return runtime.Count > 0 ? runtime : found;
    }

    static bool IsLink(string path) => new FileInfo(path).LinkTarget != null;

    /// <summary>Повний шлях, у якому кожну теку-посилання (junction/symlink) замінено її справжньою текою.</summary>
    static string? RealPath(string path)
    {
        try
        {
            string full = Path.GetFullPath(path);
            string current = Path.GetPathRoot(full)!;
            var parts = full.Substring(current.Length).Split(Path.DirectorySeparatorChar, StringSplitOptions.RemoveEmptyEntries);
            for (int i = 0; i < parts.Length; i++)
            {
                current = Path.Combine(current, parts[i]);
                if (i == parts.Length - 1) break;
                var di = new DirectoryInfo(current);
                if (di.LinkTarget != null && di.ResolveLinkTarget(true) is FileSystemInfo target) current = target.FullName;
            }
            return Path.GetFullPath(current);
        }
        catch { return null; }
    }

    static Candidate Classify(string target, PatchInfo info)
    {
        var fi = new FileInfo(target);
        if (!fi.Exists) return new(target, State.Incompatible, null, "файлу немає");
        if (!fi.Name.Equals("gamedata.bin", StringComparison.OrdinalIgnoreCase))
            return new(target, State.Incompatible, null, "це не gamedata.bin");
        if (fi.Length == info.PatchedBytes || fi.Length == info.BaseBytes)
        {
            string sha = Sha(target, "Перевіряю гру");
            if (sha == info.PatchedSha) return new(target, State.Installed, null, "українізатор цієї версії вже встановлено");
            if (sha == info.BaseSha) return new(target, State.Clean, target, "чиста оригінальна гра — можна встановлювати");
        }
        var backup = FindCleanBackup(fi.DirectoryName!, info);
        if (backup != null) return new(target, State.CleanBackup, backup, "інша версія; поруч є чистий оригінал");
        return new(target, State.Incompatible, null, "несумісна або змінена версія gamedata.bin");
    }

    static string? FindCleanBackup(string dir, PatchInfo info)
    {
        var state = ReadState(dir);
        var names = new List<string>();
        if (state?.Backup is string sb) names.Add(sb);
        try
        {
            names.AddRange(Directory.EnumerateFiles(dir, "gamedata.bin*")
                .Where(p => p.EndsWith(".bak", StringComparison.OrdinalIgnoreCase) || p.EndsWith(".orig", StringComparison.OrdinalIgnoreCase))
                .OrderByDescending(p => p.Contains("ORIGINAL", StringComparison.OrdinalIgnoreCase)));
        }
        catch { }
        foreach (var p in names.Distinct(StringComparer.OrdinalIgnoreCase))
        {
            var fi = new FileInfo(p);
            if (!fi.Exists || fi.Length != info.BaseBytes || IsLink(p)) continue;
            if (Sha(p, "Перевіряю резервну копію") == info.BaseSha) return fi.FullName;
        }
        return null;
    }

    // ------------------------------------------------------------ встановлення

    static int Install(Candidate c, PatchInfo info, string patch)
    {
        string dir = Path.GetDirectoryName(c.Target)!;
        string stamp = DateTime.UtcNow.ToString("yyyyMMdd_HHmmss");
        EnsureNotLocked(c.Target);
        long need = info.PatchedBytes + 128L * 1024 * 1024;
        long free = new DriveInfo(Path.GetPathRoot(c.Target)!).AvailableFreeSpace;
        if (free < need) throw new IOException($"Замало місця на диску: потрібно ≈{need / 1073741824.0:F2} ГіБ вільного простору.");

        string staged = Path.Combine(dir, $"gamedata.bin.UA_NEW_{stamp}.tmp");
        Console.WriteLine("Збираю локалізований gamedata.bin (оригінал поки не змінюється)…");
        Delta.Apply(c.CleanSource!, patch, staged, info, Progress("Збірка", info.PatchedBytes));
        EndProgress();

        string backup, previous = "";
        if (c.State == State.Clean)
        {
            // Чистий оригінал просто перейменовується в резервну копію: миттєво й без додаткового місця.
            backup = FreeName(Path.Combine(dir, "gamedata.bin.UA_ORIGINAL.bak"), stamp);
            File.Move(c.Target, backup);
        }
        else
        {
            backup = c.CleanSource!;
            previous = FreeName(Path.Combine(dir, $"gamedata.bin.UA_PREVIOUS_{stamp}.bak"), stamp);
            File.Move(c.Target, previous);
        }
        try { File.Move(staged, c.Target); }
        catch
        {
            File.Move(c.State == State.Clean ? backup : previous, c.Target); // повертаємо як було
            throw;
        }
        WriteState(dir, new InstallState(info.Version, info.PatchedSha, c.Target, backup, info.BaseSha, DateTime.UtcNow.ToString("o")));
        Ok("\nУкраїнізатор встановлено!");
        Console.WriteLine("Гра:              " + c.Target);
        Console.WriteLine("Оригінал (копія): " + backup);
        if (previous != "") Console.WriteLine("Попередня версія: " + previous + "\n  (її можна видалити, якщо вона вам не потрібна)");
        Console.WriteLine("\nЩоб повернути оригінал — запустіть цей інсталятор ще раз і виберіть «Відкотити».");
        return 0;
    }

    static int Restore(Candidate c, PatchInfo info)
    {
        string dir = Path.GetDirectoryName(c.Target)!;
        var state = ReadState(dir);
        string? backup = state?.Backup is string b && File.Exists(b) ? b : FindCleanBackup(dir, info);
        if (backup == null) throw new FileNotFoundException("Не знайдено резервної копії оригінального gamedata.bin поруч із грою.");
        string expected = state?.BackupSha ?? info.BaseSha;
        if (Sha(backup, "Перевіряю резервну копію") != expected)
            throw new InvalidDataException("Резервна копія не збігається за SHA-256. Відкат зупинено.");
        string current = Sha(c.Target, "Перевіряю гру");
        if (current != info.PatchedSha && current != state?.InstalledSha)
        {
            Warn("Поточний gamedata.bin не схожий на цей українізатор (його могли змінити після встановлення).");
            if (!Confirm("Все одно повернути оригінал? Поточний файл збережу як .bak.")) return 1;
        }
        if (!Confirm($"Повернути оригінальну гру з копії\n  {backup}?")) return 1;
        EnsureNotLocked(c.Target);
        string stamp = DateTime.UtcNow.ToString("yyyyMMdd_HHmmss");
        bool keep = current != info.PatchedSha;
        string removed = keep ? FreeName(Path.Combine(dir, $"gamedata.bin.UA_REMOVED_{stamp}.bak"), stamp)
                              : Path.Combine(dir, $"gamedata.bin.UA_REMOVING_{stamp}.tmp");
        File.Move(c.Target, removed);
        try { File.Move(backup, c.Target); }
        catch { File.Move(removed, c.Target); throw; }
        if (!keep) File.Delete(removed); // перекладений файл завжди можна відтворити інсталятором
        try { File.Delete(Path.Combine(dir, StateName)); } catch { }
        Ok("\nОригінальну гру відновлено: " + c.Target);
        if (keep) Console.WriteLine("Знятий файл збережено: " + removed);
        return 0;
    }

    static void EnsureNotLocked(string path)
    {
        try { using var _ = new FileStream(path, FileMode.Open, FileAccess.ReadWrite, FileShare.None); }
        catch (IOException) { throw new IOException("gamedata.bin зараз відкритий іншою програмою. Закрийте гру та Project Nativ і спробуйте ще раз."); }
    }

    static string FreeName(string path, string stamp)
    {
        if (!File.Exists(path)) return path;
        string alt = path.EndsWith(".bak") ? path[..^4] + "_" + stamp + ".bak" : path + "_" + stamp;
        for (int i = 2; File.Exists(alt); i++) alt = path + $"_{stamp}_{i}";
        return alt;
    }

    // ------------------------------------------------------------------ стан

    sealed record InstallState(string Version, string InstalledSha, string Target, string Backup, string BackupSha, string Time);

    static InstallState? ReadState(string dir)
    {
        try
        {
            var path = Path.Combine(dir, StateName);
            if (!File.Exists(path)) return null;
            using var doc = JsonDocument.Parse(File.ReadAllBytes(path));
            var r = doc.RootElement;
            string G(string k) => r.TryGetProperty(k, out var v) ? v.GetString() ?? "" : "";
            return new InstallState(G("version"), G("installed_sha256"), G("target"), G("backup"), G("backup_sha256"), G("time"));
        }
        catch { return null; }
    }

    static void WriteState(string dir, InstallState s)
    {
        using var ms = new MemoryStream();
        using (var w = new Utf8JsonWriter(ms, new JsonWriterOptions { Indented = true, Encoder = System.Text.Encodings.Web.JavaScriptEncoder.UnsafeRelaxedJsonEscaping }))
        {
            w.WriteStartObject();
            w.WriteString("format", "GA_UA_INSTALL_STATE_V1");
            w.WriteString("version", s.Version);
            w.WriteString("installed_sha256", s.InstalledSha);
            w.WriteString("target", s.Target);
            w.WriteString("backup", s.Backup);
            w.WriteString("backup_sha256", s.BackupSha);
            w.WriteString("time", s.Time);
            w.WriteEndObject();
        }
        File.WriteAllBytes(Path.Combine(dir, StateName), ms.ToArray());
    }

    // ------------------------------------------------------------- утиліти

    static string Sha(string path, string label)
    {
        var full = Path.GetFullPath(path);
        var fi = new FileInfo(full);
        string key = full + "|" + fi.Length + "|" + fi.LastWriteTimeUtc.Ticks;
        if (HashCache.TryGetValue(key, out var cached)) return cached;
        using var f = new FileStream(full, FileMode.Open, FileAccess.Read, FileShare.Read, 1 << 20);
        using var h = IncrementalHash.CreateHash(HashAlgorithmName.SHA256);
        var buf = new byte[4 << 20];
        var report = Progress(label, f.Length);
        long done = 0; int n;
        while ((n = f.Read(buf, 0, buf.Length)) > 0) { h.AppendData(buf, 0, n); done += n; report(done); }
        EndProgress();
        return HashCache[key] = Convert.ToHexStringLower(h.GetHashAndReset());
    }

    static int lastPct = -1;
    static Action<long> Progress(string label, long total)
    {
        lastPct = -1;
        return done =>
        {
            int pct = total > 0 ? (int)(done * 100 / total) : 100;
            if (pct == lastPct) return;
            lastPct = pct;
            int filled = pct / 4;
            Console.Write($"\r  {label}: [{new string('#', filled)}{new string('.', 25 - filled)}] {pct,3}%");
        };
    }
    static void EndProgress() { if (lastPct >= 0) Console.WriteLine(); lastPct = -1; }

    static void Header(string text)
    {
        var line = new string('═', Math.Min(76, text.Length + 4));
        Color(ConsoleColor.Yellow, () => Console.WriteLine($"{line}\n  {text}\n{line}"));
    }
    static void Ok(string t) => Color(ConsoleColor.Green, () => Console.WriteLine(t));
    static void Warn(string t) => Color(ConsoleColor.Yellow, () => Console.WriteLine(t));
    static void Error(string t) => Color(ConsoleColor.Red, () => Console.WriteLine(t));
    static void Color(ConsoleColor c, Action a)
    {
        var old = Console.ForegroundColor;
        try { Console.ForegroundColor = c; a(); } finally { Console.ForegroundColor = old; }
    }

    static string? Ask(string prompt) { Console.Write(prompt); return Console.ReadLine(); }

    static bool Confirm(string question)
    {
        Console.WriteLine(question);
        if (AutoYes) { Console.WriteLine("[--yes] так"); return true; }
        return AskKey("Enter / Т — так, Н / 0 — ні: ", "ТтYy1\rНнNn0") is 'Т' or 'т' or 'Y' or 'y' or '1' or '\r';
    }

    static char AskKey(string prompt, string allowed)
    {
        if (AutoYes) return allowed[0];
        while (true)
        {
            var s = Ask(prompt);
            if (s == null) return '0';
            s = s.Trim();
            if (s.Length == 0 && allowed.Contains('\r')) return '\r';
            if (s.Length > 0 && allowed.Contains(s[0])) return s[0];
        }
    }

    static int ChooseIndex(int count)
    {
        if (AutoYes) return 0;
        while (true)
        {
            var s = Ask($"Номер копії (1–{count}): ");
            if (s == null) throw new OperationCanceledException("Скасовано.");
            if (int.TryParse(s.Trim(), out int n) && n >= 1 && n <= count) return n - 1;
        }
    }

    static void Pause()
    {
        if (NoPause || Console.IsInputRedirected) return;
        Console.Write("\nНатисніть Enter, щоб закрити вікно…");
        Console.ReadLine();
    }
}
