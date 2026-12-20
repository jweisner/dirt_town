// Dirt Town Mod Installer
//
// Applies .dtpatch mods (see tools/dtpatch.py for the format) to the player's
// own data.pack, so mods can be shared without the game's files. Keeps the
// shipped pack as data.pack.orig and records what it did in data.pack.modinfo
// (the same record tools/dtmod.py keeps). Every install starts again from
// data.pack.orig, so installing twice never stacks.
//
// The mod comes built into the exe (dtmod.py package embeds a zip of the patch
// and its files as the resource "mod.zip"), so the exe works on its own, even
// run straight from the download zip. .dtpatch files beside the exe, or in a
// mods/ folder beside it, are used instead when present.
//
// Before installing it downloads the latest release of each mod from GitHub
// (when that is newer than the copy it has) into a temporary folder, and checks that the game's
// Steam build matches the one the mod was made for (the patch's 'game:' line);
// if not, the player has to confirm.
//
// Usage: DirtTownModInstaller.exe [--install | --restore] [--game DIR] [--yes]
//                                 [--offline] [--ignore-version]
//   With no action it shows a menu. --yes skips the closing "press Enter" and
//   never asks (a version mismatch then stops unless --ignore-version).
//   --offline skips the download.

using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.IO.Compression;
using System.Linq;
using System.Net;
using System.Net.Http;
using System.Runtime.Serialization;
using System.Runtime.Serialization.Json;
using System.Security.Cryptography;
using System.Text;
using System.Text.RegularExpressions;
using Microsoft.Win32;

namespace DirtTownModInstaller
{
    class Fail : Exception { public Fail(string m) : base(m) { } }

    // ------------------------------------------------------------------ pack

    class Entry
    {
        public string Name; public byte Flags; public long Offset, RawSize, StoredSize;
    }

    static class Pack
    {
        static readonly byte[] Key = Hex("13d27a8adf022f76cac10a0a53bec444b6d5165d27bff9685ee55d3fecd6f75a");
        static readonly HashSet<string> StoredExt = new HashSet<string> { "png", "jpg", "wav" };
        const int Align = 32;

        static byte[] Hex(string h) =>
            Enumerable.Range(0, h.Length / 2).Select(i => Convert.ToByte(h.Substring(i * 2, 2), 16)).ToArray();

        public static void Xor(byte[] buf, int count, long fileOffset)
        {
            int k = (int)(fileOffset % 32);
            for (int i = 0; i < count; i++) { buf[i] ^= Key[k]; k = (k + 1) & 31; }
        }

        static byte[] ReadAt(FileStream f, long offset, long count)
        {
            var buf = new byte[count];
            f.Position = offset;
            int got = 0;
            while (got < count)
            {
                int n = f.Read(buf, got, (int)(count - got));
                if (n == 0) throw new Fail("data.pack ended early; it may be damaged");
                got += n;
            }
            return buf;
        }

        public static List<Entry> ReadIndex(FileStream f)
        {
            if (f.Length < 32) throw new Fail("this is not a Dirt Town data.pack");
            var h = ReadAt(f, 0, 32);
            Xor(h, 24, 0);
            if (h[0] != 0x57 || h[1] != 0x9b || h[2] != 0x3d || h[3] != 0xda)
                throw new Fail("this is not a Dirt Town data.pack");
            if (BitConverter.ToUInt32(h, 4) != 1) throw new Fail("unknown data.pack version");
            long ioff = BitConverter.ToInt64(h, 8), isz = BitConverter.ToInt64(h, 16);
            var idx = ReadAt(f, ioff, isz);
            Xor(idx, idx.Length, ioff);
            int p = 0; uint count = BitConverter.ToUInt32(idx, p); p += 4;
            var list = new List<Entry>();
            for (uint i = 0; i < count; i++)
            {
                int nl = BitConverter.ToUInt16(idx, p); p += 2;
                var e = new Entry { Name = Encoding.UTF8.GetString(idx, p, nl) }; p += nl;
                e.Flags = idx[p++];
                e.Offset = BitConverter.ToInt64(idx, p); e.RawSize = BitConverter.ToInt64(idx, p + 8);
                e.StoredSize = BitConverter.ToInt64(idx, p + 16); p += 24;
                list.Add(e);
            }
            return list;
        }

        // Stored bytes of an entry, decrypted (still compressed when Flags == 1).
        public static byte[] Stored(FileStream f, Entry e)
        {
            var b = ReadAt(f, e.Offset, e.StoredSize);
            Xor(b, b.Length, e.Offset);
            return b;
        }

        public static byte[] Content(FileStream f, Entry e)
        {
            var s = Stored(f, e);
            if (e.Flags == 0) return s;
            if (e.Flags != 1) throw new Fail($"{e.Name}: unknown storage flag {e.Flags}");
            using (var ms = new MemoryStream(s))
            using (var d = new DeflateStream(ms, CompressionMode.Decompress))
            using (var o = new MemoryStream())
            {
                d.CopyTo(o);
                if (o.Length != e.RawSize) throw new Fail($"{e.Name}: wrong size after unpacking");
                return o.ToArray();
            }
        }

        public static (byte flags, byte[] stored) Encode(string name, byte[] raw)
        {
            int dot = name.LastIndexOf('.');
            string ext = dot < 0 ? "" : name.Substring(dot + 1).ToLowerInvariant();
            if (StoredExt.Contains(ext)) return (0, raw);
            using (var ms = new MemoryStream())
            {
                using (var d = new DeflateStream(ms, CompressionLevel.Optimal, true)) d.Write(raw, 0, raw.Length);
                return (1, ms.ToArray());
            }
        }

        // Writes a pack: entries from `source` in order, with `changed` content
        // (raw bytes) replacing or adding files. Padding and the last 8 header
        // bytes are raw zeros, as in the shipped pack.
        public static void Write(string path, FileStream source, List<Entry> entries, Dictionary<string, byte[]> changed)
        {
            var outEntries = new List<Entry>();
            var names = entries.Select(e => e.Name).ToList();
            names.AddRange(changed.Keys.Where(k => !entries.Any(e => e.Name == k)).OrderBy(k => k, StringComparer.Ordinal));
            var byName = entries.ToDictionary(e => e.Name);
            using (var f = new FileStream(path, FileMode.Create, FileAccess.Write))
            {
                f.Write(new byte[Align], 0, Align);
                long pos = Align;
                foreach (var name in names)
                {
                    long pad = (Align - pos % Align) % Align;
                    if (pad > 0) { f.Write(new byte[pad], 0, (int)pad); pos += pad; }
                    byte flags; byte[] blob; long rawSize;
                    if (changed.TryGetValue(name, out var raw))
                    {
                        (flags, blob) = Encode(name, raw); rawSize = raw.Length;
                    }
                    else
                    {
                        var e = byName[name];
                        flags = e.Flags; blob = Stored(source, e); rawSize = e.RawSize;
                    }
                    var enc = (byte[])blob.Clone();
                    Xor(enc, enc.Length, pos);
                    f.Write(enc, 0, enc.Length);
                    outEntries.Add(new Entry { Name = name, Flags = flags, Offset = pos, RawSize = rawSize, StoredSize = blob.Length });
                    pos += blob.Length;
                }
                var idx = new MemoryStream();
                var w = new BinaryWriter(idx);
                w.Write((uint)outEntries.Count);
                foreach (var e in outEntries)
                {
                    var nb = Encoding.UTF8.GetBytes(e.Name);
                    w.Write((ushort)nb.Length); w.Write(nb); w.Write(e.Flags);
                    w.Write(e.Offset); w.Write(e.RawSize); w.Write(e.StoredSize);
                }
                var ib = idx.ToArray();
                Xor(ib, ib.Length, pos);
                f.Write(ib, 0, ib.Length);
                var header = new byte[32];
                new byte[] { 0x57, 0x9b, 0x3d, 0xda }.CopyTo(header, 0);
                BitConverter.GetBytes(1u).CopyTo(header, 4);
                BitConverter.GetBytes(pos).CopyTo(header, 8);
                BitConverter.GetBytes((long)ib.Length).CopyTo(header, 16);
                Xor(header, 24, 0);
                f.Position = 0;
                f.Write(header, 0, 32);
            }
        }
    }

    // ----------------------------------------------------------------- patch

    class Op
    {
        public string Kind, Table, Where, Key, Value, Expect;
        public List<string> Lines;
    }

    class Patch
    {
        public string Name, Version, Description, Game, Path;
        public List<(string file, List<Op> ops)> Files = new List<(string, List<Op>)>();

        static readonly Regex Header = new Regex(@"^\[\[?[^\[\]\s]+\]\]?\s*(#.*)?$");
        static readonly Regex TableSpec = new Regex(@"^(\[\[[^\]]+\]\]|\[[^\]]*\])\s*(?:\(([^)]*)\))?\s*");
        static readonly Regex KeyLine = new Regex(@"^(\s*)([A-Za-z0-9_\-]+)\s*=\s*(.*?)\s*$");
        static readonly Regex NodeSpec = new Regex(@"^(\S+)\s+(rotation|position|stretch|scale)\s*=\s*(\[[^\]]*\])(?:\s+was\s+(\[[^\]]*\]))?$");
        static readonly Regex MetaLine = new Regex(@"^[a-z][a-z_]*:");

        static string Norm(string kv)
        {
            var m = KeyLine.Match(kv);
            return m.Success ? $"{m.Groups[2].Value} = {m.Groups[3].Value}" : kv.Trim();
        }

        public static Patch Load(string path)
        {
            var lines = File.ReadAllText(path, new UTF8Encoding(false)).Replace("\r\n", "\n").Split('\n');
            if (lines.Length == 0 || lines[0].Trim() != "dtpatch 1") throw new Fail($"{System.IO.Path.GetFileName(path)} is not a dtpatch 1 file");
            var p = new Patch { Path = path, Name = System.IO.Path.GetFileNameWithoutExtension(path) };
            List<Op> cur = null;
            var expects = new Dictionary<string, string>();
            string curFile = null;
            for (int i = 1; i < lines.Length; i++)
            {
                string line = lines[i].Trim();
                if (line.Length == 0 || line.StartsWith("#")) continue;
                if (cur == null && MetaLine.IsMatch(line))
                {
                    int colon = line.IndexOf(':');
                    string val = line.Substring(colon + 1).Trim();
                    switch (line.Substring(0, colon))
                    {
                        case "name": p.Name = val; break;
                        case "version": p.Version = val; break;
                        case "description": p.Description = val; break;
                        case "game": p.Game = val; break;
                    }
                    continue;                                   // unknown header keys are ignored
                }
                int sp = line.IndexOf(' ');
                string word = sp < 0 ? line : line.Substring(0, sp), rest = sp < 0 ? "" : line.Substring(sp + 1);
                if (word == "file") { curFile = rest.Trim(); cur = new List<Op>(); p.Files.Add((curFile, cur)); continue; }
                if (cur == null) throw new Fail($"{p.Name}: line {i + 1}: '{word}' before any 'file'");
                if (word == "set" || word == "expect")
                {
                    var m = TableSpec.Match(rest);
                    if (!m.Success) throw new Fail($"{p.Name}: line {i + 1}: bad table");
                    var km = KeyLine.Match(rest.Substring(m.Length));
                    if (!km.Success) throw new Fail($"{p.Name}: line {i + 1}: expected 'key = value'");
                    var op = new Op
                    {
                        Kind = word, Table = m.Groups[1].Value,
                        Where = m.Groups[2].Success ? Norm(m.Groups[2].Value) : null,
                        Key = km.Groups[2].Value, Value = km.Groups[3].Value
                    };
                    string id = $"{curFile}\u0001{op.Table}\u0001{op.Where}\u0001{op.Key}";
                    if (word == "expect") expects[id] = op.Value;
                    else { if (expects.TryGetValue(id, out var ex)) { op.Expect = ex; expects.Remove(id); } cur.Add(op); }
                }
                else if (word == "append")
                {
                    var body = new List<string>();
                    i++;
                    for (; i < lines.Length && lines[i].Trim() != "end"; i++)
                    {
                        var l = lines[i].TrimStart();
                        if (!l.StartsWith("|")) throw new Fail($"{p.Name}: line {i + 1}: append lines start with '|'");
                        l = l.Substring(1);
                        body.Add(l.StartsWith(" ") ? l.Substring(1) : l);
                    }
                    if (i >= lines.Length) throw new Fail($"{p.Name}: append without 'end'");
                    cur.Add(new Op { Kind = "append", Lines = body });
                }
                else if (word == "node")
                {
                    var m = NodeSpec.Match(rest.Trim());
                    if (!m.Success || !curFile.EndsWith(".mesh")) throw new Fail($"{p.Name}: line {i + 1}: bad node edit");
                    cur.Add(new Op { Kind = "node", Table = m.Groups[1].Value, Key = m.Groups[2].Value, Value = m.Groups[3].Value,
                                     Expect = m.Groups[4].Success ? m.Groups[4].Value : null });
                }
                else if (word == "replace") cur.Add(new Op { Kind = "replace" });
                else throw new Fail($"{p.Name}: line {i + 1}: unknown instruction '{word}'");
            }
            return p;
        }

        static (int s, int e)? FindBlock(List<string> lines, string table, string where)
        {
            string head = null; int start = 0;
            var blocks = new List<(string head, int s, int e)>();
            for (int n = 0; n < lines.Count; n++)
                if (Header.IsMatch(lines[n]))
                {
                    blocks.Add((head, start, n));
                    head = lines[n].Split('#')[0].Trim(); start = n + 1;
                }
            blocks.Add((head, start, lines.Count));
            foreach (var b in blocks)
            {
                if (table == "[]") { if (b.head == null) return (b.s, b.e); continue; }
                if (b.head != table) continue;
                if (where == null) return (b.s, b.e);
                for (int n = b.s; n < b.e; n++) if (Norm(lines[n]) == where) return (b.s, b.e);
            }
            return null;
        }

        public static string Apply(string text, List<Op> ops, Action<string> warn)
        {
            var lines = text.Split('\n').ToList();
            bool trailing = lines.Count > 0 && lines[lines.Count - 1] == "";
            if (trailing) lines.RemoveAt(lines.Count - 1);
            foreach (var op in ops)
            {
                if (op.Kind == "append") { lines.AddRange(op.Lines); continue; }
                if (op.Kind == "node") throw new Fail("node edits only apply to .mesh files");
                var blk = FindBlock(lines, op.Table, op.Where);
                string newline = $"{op.Key} = {op.Value}";
                if (blk == null)
                {
                    if (op.Table.StartsWith("[[") || op.Table == "[]") throw new Fail($"no table {op.Table} {op.Where}");
                    lines.Add(op.Table); lines.Add(newline); continue;
                }
                var (s, e) = blk.Value;
                int hit = -1;
                for (int n = s; n < e; n++)
                {
                    var m = KeyLine.Match(lines[n]);
                    if (m.Success && m.Groups[2].Value == op.Key) { hit = n; break; }
                }
                if (hit < 0)
                {
                    int last = e;
                    while (last > s && lines[last - 1].Trim().Length == 0) last--;
                    lines.Insert(last, newline);
                    continue;
                }
                var km = KeyLine.Match(lines[hit]);
                int end = ValueEnd(lines, hit, e);
                if (end < 0) throw new Fail($"{op.Key} in {op.Table} has a value that never closes; cannot set it");
                string old = string.Join(" ", new[] { km.Groups[3].Value }.Concat(lines.Skip(hit + 1).Take(end - hit).Select(l => l.Trim())));
                if (op.Expect != null && Squash(old) != Squash(op.Expect) && Squash(old) != Squash(op.Value))
                    warn($"  note: {op.Table} {op.Key} is now {old} in the game (the mod expected {op.Expect}); setting it to {op.Value} anyway");
                lines.RemoveRange(hit, end - hit + 1);
                lines.Insert(hit, km.Groups[1].Value + newline);
            }
            return string.Join("\n", lines) + (trailing ? "\n" : "");
        }

        /// Last line of the value starting on line `start` (arrays may span lines), or -1.
        static int ValueEnd(List<string> lines, int start, int end)
        {
            int depth = 0;
            for (int n = start; n < end; n++)
            {
                depth += lines[n].Count(c => c == '[' || c == '{') - lines[n].Count(c => c == ']' || c == '}');
                if (depth <= 0) return n;
            }
            return -1;
        }

        static string Squash(string v) => Regex.Replace(Regex.Replace(v, @"\s+", ""), @",(?=[\]}])", "");

        // ----- meshes: header 24 bytes, then 64 per part (name 32, parent i32, position 3 f32, rotation 4 f32)

        static float[] Floats(string text, int count) => Numbers(text, count).Select(x => (float)x).ToArray();

        static double[] Numbers(string text, int count)
        {
            var parts = text.Trim().Trim('[', ']').Split(',');
            var v = new double[count];
            if (parts.Length != count) throw new Fail($"expected {count} numbers in '{text}'");
            for (int i = 0; i < count; i++)
                if (!double.TryParse(parts[i], System.Globalization.NumberStyles.Float, System.Globalization.CultureInfo.InvariantCulture, out var d)
                    || double.IsNaN(d) || double.IsInfinity(d)) throw new Fail($"expected {count} numbers in '{text}'");
                else v[i] = d;
            return v;
        }

        public static byte[] ApplyMesh(byte[] data, List<Op> ops, Action<string> warn)
        {
            var o = (byte[])data.Clone();
            if (o.Length < 24 || Encoding.ASCII.GetString(o, 0, 4) != "DIGM" || BitConverter.ToUInt32(o, 4) != 2) throw new Fail("not a version 2 mesh");
            long count = BitConverter.ToUInt32(o, 8);
            long prims = BitConverter.ToUInt32(o, 12), nverts = BitConverter.ToUInt32(o, 16), nidx = BitConverter.ToUInt32(o, 20);
            long verts = 24 + 64 * count + 20 * prims;      // then 28 bytes a vertex, then u32 indices
            if (verts + 28 * nverts + 4 * nidx != o.Length) throw new Fail("the mesh is not laid out as expected");
            HashSet<int> OwnVertices(int part)
            {
                var found = new HashSet<int>();
                for (int p = (int)(24 + 64 * count); p < verts; p += 20)
                {
                    if (24 + 64L * BitConverter.ToUInt32(o, p) != part) continue;
                    long first = BitConverter.ToUInt32(o, p + 8), n = BitConverter.ToUInt32(o, p + 12), b = BitConverter.ToUInt32(o, p + 16);
                    for (long k = first; k < first + n; k++)
                        found.Add((int)(verts + 28 * (b + BitConverter.ToUInt32(o, (int)(verts + 28 * nverts + 4 * k)))));
                }
                return found;
            }
            var at = new Dictionary<string, int>();
            for (int i = 0; i < count; i++)
            {
                int s = 24 + 64 * i, len = 0;
                while (len < 32 && o[s + len] != 0) len++;
                at[Encoding.ASCII.GetString(o, s, len)] = s;
            }
            foreach (var op in ops)
            {
                if (op.Kind != "node") throw new Fail($"'{op.Kind}' does not apply to a mesh");
                bool many = op.Table.EndsWith("*");
                if (op.Key == "stretch" || op.Key == "scale")
                {
                    var hit = at.Where(k => many ? k.Key.StartsWith(op.Table.Substring(0, op.Table.Length - 1), StringComparison.Ordinal) : k.Key == op.Table).ToList();
                    if (hit.Count == 0) throw new Fail($"the mesh has no part {op.Table}");
                    var v = Numbers(op.Value, op.Key == "stretch" ? 5 : 3);
                    int moved = 0;
                    foreach (var part in hit)
                        foreach (int s in OwnVertices(part.Value))
                        {
                            var p = new double[3];
                            for (int i = 0; i < 3; i++) p[i] = BitConverter.ToSingle(o, s + 4 * i);
                            if (op.Key == "stretch" && !((double)(p[0] * v[0]) + (double)(p[1] * v[1]) + (double)(p[2] * v[2]) > v[3])) continue;
                            for (int i = 0; i < 3; i++)
                                BitConverter.GetBytes((float)(op.Key == "scale" ? p[i] * v[i] : p[i] + v[i] * v[4])).CopyTo(o, s + 4 * i);
                            moved++;
                        }
                    if (moved == 0) throw new Fail($"{op.Table} {op.Key} moves nothing");
                    continue;
                }
                if (!at.TryGetValue(op.Table, out int off)) throw new Fail($"the mesh has no part {op.Table}");
                int n = op.Key == "rotation" ? 4 : 3;
                off += op.Key == "rotation" ? 48 : 36;
                var want = Floats(op.Value, n);
                if (op.Expect != null)
                {
                    var exp = Floats(op.Expect, n);
                    var old = Enumerable.Range(0, n).Select(i => BitConverter.ToSingle(o, off + 4 * i)).ToArray();
                    bool Same(float[] b) => old.Zip(b, (x, y) => Math.Abs(x - y) < 1e-4).All(x => x);
                    if (!Same(exp) && !Same(want))
                        warn($"  note: {op.Table} {op.Key} has changed in the game (the mod expected {op.Expect}); setting it to {op.Value} anyway");
                }
                for (int i = 0; i < n; i++) BitConverter.GetBytes(want[i]).CopyTo(o, off + 4 * i);
            }
            return o;
        }

        static ulong Fnv1a64(byte[] data)
        {
            ulong h = 0xcbf29ce484222325;
            unchecked { foreach (var b in data) h = (h ^ b) * 0x100000001b3; }
            return h;
        }

        /// The .coarse made for oldMesh, stamped for newMesh; null if it was not made for it.
        /// Right because node edits keep every vertex's number, which is all a .coarse refers to.
        public static byte[] RestampCoarse(byte[] coarse, byte[] oldMesh, byte[] newMesh)
        {
            if (coarse.Length < 16 || Encoding.ASCII.GetString(coarse, 0, 4) != "DIGC" || BitConverter.ToUInt64(coarse, 8) != Fnv1a64(oldMesh)) return null;
            var o = (byte[])coarse.Clone();
            BitConverter.GetBytes(Fnv1a64(newMesh)).CopyTo(o, 8);
            return o;
        }
    }

    // ------------------------------------------------------------- releases

#pragma warning disable CS0649   // filled in by DataContractJsonSerializer
    [DataContract] class GhAsset
    {
        [DataMember(Name = "name")] public string Name;
        [DataMember(Name = "browser_download_url")] public string Url;
    }

    [DataContract] class GhRelease
    {
        [DataMember(Name = "tag_name")] public string Tag;
        [DataMember(Name = "draft")] public bool Draft;
        [DataMember(Name = "prerelease")] public bool Prerelease;
        [DataMember(Name = "assets")] public GhAsset[] Assets;
    }

#pragma warning restore CS0649

    static class Releases
    {
        const string Api = "https://api.github.com/repos/jweisner/dirt_town/releases?per_page=100";

        static HttpClient Client()
        {
            ServicePointManager.SecurityProtocol |= SecurityProtocolType.Tls12;
            var c = new HttpClient { Timeout = TimeSpan.FromSeconds(30) };
            c.DefaultRequestHeaders.UserAgent.ParseAdd("DirtTownModInstaller/1.2");
            return c;
        }

        static System.Version ParseVersion(string s) =>
            System.Version.TryParse(s, out var v) && s.Count(ch => ch == '.') == 2 ? v : null;

        // Swaps each patch for its newest GitHub release when that is newer, unpacked into a
        // temporary folder. Never throws: on any failure the patch it has is kept.
        public static List<Patch> Update(List<Patch> patches)
        {
            if (patches.Count == 0) return patches;
            Console.WriteLine("Checking GitHub for newer versions of the mods...");
            GhRelease[] releases;
            try
            {
                using (var c = Client())
                {
                    c.DefaultRequestHeaders.Accept.ParseAdd("application/vnd.github+json");
                    var json = c.GetByteArrayAsync(Api).GetAwaiter().GetResult();
                    using (var ms = new MemoryStream(json))
                        releases = (GhRelease[])new DataContractJsonSerializer(typeof(GhRelease[])).ReadObject(ms);
                }
            }
            catch (Exception e)
            {
                Console.WriteLine($"  could not check ({Inner(e)}); using the version this installer has.\n");
                return patches;
            }
            var result = new List<Patch>();
            foreach (var p in patches)
            {
                try { result.Add(UpdateOne(p, releases) ?? p); }
                catch (Exception e) { Console.WriteLine($"  {p.Name}: download failed ({Inner(e)}); using {p.Version ?? "the version this installer has"}"); result.Add(p); }
            }
            Console.WriteLine();
            return result;
        }

        static string Inner(Exception e)
        {
            while (e.InnerException != null) e = e.InnerException;
            return e.Message;
        }

        static Patch UpdateOne(Patch p, GhRelease[] releases)
        {
            string prefix = p.Name + "-v";
            var best = releases
                .Where(r => !r.Draft && !r.Prerelease && r.Tag != null && r.Tag.StartsWith(prefix, StringComparison.Ordinal))
                .Select(r => (r, ver: r.Tag.Substring(prefix.Length)))
                .Where(x => ParseVersion(x.ver) != null)
                .OrderByDescending(x => ParseVersion(x.ver))
                .FirstOrDefault();
            if (best.r == null) { Console.WriteLine($"  {p.Name}: no releases found; using {p.Version ?? "the version this installer has"}"); return null; }
            var local = p.Version == null ? null : ParseVersion(p.Version);
            if (local != null && local >= ParseVersion(best.ver))
            {
                Console.WriteLine($"  {p.Name} {p.Version} is the latest");
                return null;
            }
            string zipName = $"{p.Name}-{best.ver}.zip";
            var asset = (best.r.Assets ?? new GhAsset[0]).FirstOrDefault(a => a.Name == zipName)
                        ?? throw new Fail($"release {best.r.Tag} has no {zipName}");
            Console.WriteLine($"  {p.Name}: downloading {best.ver} (this installer has {p.Version ?? "no version"})...");
            byte[] zip;
            using (var c = Client()) zip = c.GetByteArrayAsync(asset.Url).GetAwaiter().GetResult();
            var fresh = Bundle.Unpack(zip, zipName, p.Name);
            if (fresh.Version != best.ver)
                throw new Fail($"{zipName} holds {fresh.Name} {fresh.Version}, not {best.ver}");
            return fresh;
        }
    }

    // A zip holding NAME.dtpatch and optionally NAME-files/ (a release zip or the
    // embedded mod.zip). Unpacked into a temporary folder removed when the program ends.
    static class Bundle
    {
        static readonly List<string> temps = new List<string>();

        public static Patch Unpack(byte[] zip, string what, string name = null)
        {
            string stage = Path.Combine(Path.GetTempPath(), "dtmod-" + Guid.NewGuid().ToString("N"));
            Directory.CreateDirectory(stage);
            temps.Add(stage);
            using (var za = new ZipArchive(new MemoryStream(zip), ZipArchiveMode.Read))
            {
                if (name == null)
                {
                    var top = za.Entries.Select(e => e.FullName).Where(n => n.EndsWith(".dtpatch") && !n.Contains("/")).ToList();
                    if (top.Count != 1) throw new Fail($"{what} should hold exactly one .dtpatch");
                    name = top[0].Substring(0, top[0].Length - ".dtpatch".Length);
                }
                string patchEntry = name + ".dtpatch", filesPrefix = name + "-files/";
                bool gotPatch = false;
                foreach (var e in za.Entries)
                {
                    string n = e.FullName.Replace('\\', '/');
                    if (n.EndsWith("/") || !(n == patchEntry || n.StartsWith(filesPrefix, StringComparison.Ordinal))) continue;
                    if (n.Split('/').Any(part => part == ".." || part == "" || part.Contains(":")))
                        throw new Fail($"unsafe path {n} in {what}");
                    string to = Path.Combine(stage, n.Replace('/', '\\'));
                    Directory.CreateDirectory(Path.GetDirectoryName(to));
                    e.ExtractToFile(to, true);
                    gotPatch |= n == patchEntry;
                }
                if (!gotPatch) throw new Fail($"{what} has no {patchEntry}");
                var p = Patch.Load(Path.Combine(stage, patchEntry));
                if (p.Name != name) throw new Fail($"{what} holds {p.Name}, not {name}");
                return p;
            }
        }

        // The mod built into this exe, or null for a plain installer.
        public static Patch Embedded()
        {
            using (var r = typeof(Bundle).Assembly.GetManifestResourceStream("mod.zip"))
            {
                if (r == null) return null;
                var ms = new MemoryStream();
                r.CopyTo(ms);
                return Unpack(ms.ToArray(), "the built-in mod");
            }
        }

        public static void Cleanup()
        {
            foreach (var t in temps) try { Directory.Delete(t, true); } catch { }
        }
    }

    // ------------------------------------------------------------- installer

    static class Program
    {
        const string AppId = "5275590";
        static bool pauseAtEnd = true, ignoreVersion = false;

        static int Main(string[] args)
        {
            Console.WriteLine("Dirt Town Mod Installer");
            Console.WriteLine("=======================\n");
            int code = 0;
            try
            {
                string action = null, game = null;
                bool offline = false;
                for (int i = 0; i < args.Length; i++)
                {
                    switch (args[i])
                    {
                        case "--install": action = "install"; break;
                        case "--restore": action = "restore"; break;
                        case "--yes": pauseAtEnd = false; break;
                        case "--game": game = args[++i]; break;
                        case "--offline": offline = true; break;
                        case "--ignore-version": ignoreVersion = true; break;
                        default: throw new Fail($"unknown option {args[i]}");
                    }
                }
                game = game ?? FindGame();
                string build = GameBuild(game);
                Console.WriteLine($"Dirt Town: {game}" + (build != null ? $" (build {build})" : ""));
                var patches = FindPatches();
                if (patches.Count == 0 && Bundle.Embedded() is Patch built) patches.Add(built);
                if (action != "restore" && !offline) patches = Releases.Update(patches);
                Console.WriteLine(patches.Count == 0 ? "Mods: none built in, and none found next to this program" :
                    "Mods:\n" + string.Join("\n", patches.Select(p => $"  {p.Name}" + (p.Version != null ? $" {p.Version}" : "") +
                        (p.Game != null ? $" (for build {p.Game})" : "") + (p.Description != null ? $": {p.Description}" : ""))));
                Console.WriteLine();
                if (action == null) action = Menu(patches.Count > 0);
                if (action == "install") Install(game, patches);
                else if (action == "restore") Restore(game);
            }
            catch (Fail f) { Console.WriteLine($"\nCannot continue: {f.Message}"); code = 1; }
            catch (Exception e) { Console.WriteLine($"\nSomething went wrong: {e}"); code = 2; }
            Bundle.Cleanup();
            if (pauseAtEnd) { Console.WriteLine("\nPress Enter to close."); Console.ReadLine(); }
            return code;
        }

        static string Menu(bool haveMods)
        {
            while (true)
            {
                Console.WriteLine("  1) Install the mods");
                Console.WriteLine("  2) Remove all mods (restore the original game files)");
                Console.WriteLine("  3) Quit");
                Console.Write("Choose 1, 2 or 3: ");
                var c = (Console.ReadLine() ?? "3").Trim();
                Console.WriteLine();
                if (c == "1" && !haveMods) { Console.WriteLine("This installer has no mod in it, and no .dtpatch files are next to it.\n"); continue; }
                if (c == "1") return "install";
                if (c == "2") return "restore";
                if (c == "3") return null;
            }
        }

        // ----- finding things

        static string ExeDir => AppDomain.CurrentDomain.BaseDirectory;

        static List<Patch> FindPatches()
        {
            var files = Directory.GetFiles(ExeDir, "*.dtpatch").ToList();
            var sub = Path.Combine(ExeDir, "mods");
            if (Directory.Exists(sub)) files.AddRange(Directory.GetFiles(sub, "*.dtpatch"));
            return files.OrderBy(f => Path.GetFileName(f), StringComparer.OrdinalIgnoreCase).Select(Patch.Load).ToList();
        }

        static bool IsGameDir(string d) => d != null && File.Exists(Path.Combine(d, "data.pack")) && File.Exists(Path.Combine(d, "dirttown.exe"));

        static string FindGame()
        {
            if (IsGameDir(ExeDir)) return Path.GetFullPath(ExeDir);
            var roots = new List<string>();
            foreach (var (hive, key, val) in new[] {
                (Registry.CurrentUser, @"Software\Valve\Steam", "SteamPath"),
                (Registry.LocalMachine, @"SOFTWARE\WOW6432Node\Valve\Steam", "InstallPath"),
                (Registry.LocalMachine, @"SOFTWARE\Valve\Steam", "InstallPath") })
            {
                try { if (hive.OpenSubKey(key)?.GetValue(val) is string s) roots.Add(s.Replace('/', '\\')); } catch { }
            }
            roots.Add(@"C:\Program Files (x86)\Steam");
            foreach (var root in roots.Distinct(StringComparer.OrdinalIgnoreCase))
            {
                var libs = new List<string> { root };
                var vdf = Path.Combine(root, "steamapps", "libraryfolders.vdf");
                if (File.Exists(vdf))
                    foreach (Match m in Regex.Matches(File.ReadAllText(vdf), "\"path\"\\s+\"([^\"]+)\""))
                        libs.Add(m.Groups[1].Value.Replace(@"\\", @"\"));
                foreach (var lib in libs)
                {
                    var acf = Path.Combine(lib, "steamapps", $"appmanifest_{AppId}.acf");
                    if (!File.Exists(acf)) continue;
                    var m = Regex.Match(File.ReadAllText(acf), "\"installdir\"\\s+\"([^\"]+)\"");
                    var dir = Path.Combine(lib, "steamapps", "common", m.Success ? m.Groups[1].Value : "Dirt Town");
                    if (IsGameDir(dir)) return dir;
                }
            }
            Console.WriteLine("Could not find Dirt Town through Steam.");
            Console.Write("Paste the Dirt Town folder (the one with dirttown.exe and data.pack): ");
            var typed = (Console.ReadLine() ?? "").Trim().Trim('"');
            if (!IsGameDir(typed)) throw new Fail("that folder does not have dirttown.exe and data.pack");
            return typed;
        }

        // Steam build id of the installed game, from the app manifest two folders up; null if unknown.
        static string GameBuild(string game)
        {
            try
            {
                var acf = Path.GetFullPath(Path.Combine(game, "..", "..", $"appmanifest_{AppId}.acf"));
                if (!File.Exists(acf)) return null;
                var m = Regex.Match(File.ReadAllText(acf), "\"buildid\"\\s+\"(\\d+)\"");
                return m.Success ? m.Groups[1].Value : null;
            }
            catch { return null; }
        }

        // Asks before installing a mod made for another game build (or one that does not say).
        static void CheckGameVersion(string game, List<Patch> patches)
        {
            string build = GameBuild(game);
            var problems = new List<string>();
            if (build == null) problems.Add("Could not read which version of Dirt Town is installed (Steam's app manifest was not found).");
            foreach (var p in patches)
            {
                string label = p.Version != null ? $"{p.Name} {p.Version}" : p.Name;
                if (p.Game == null) problems.Add($"{label} does not say which version of Dirt Town it was made for.");
                else if (build != null && p.Game != build) problems.Add($"{label} was made for Dirt Town build {p.Game}, but yours is build {build}.");
                else if (build == null) problems.Add($"{label} was made for Dirt Town build {p.Game}.");
            }
            if (problems.Count == 0) { Console.WriteLine($"Game version: build {build}, as the mods expect."); return; }
            Console.WriteLine("\nThe game version does not match:");
            foreach (var m in problems) Console.WriteLine($"  {m}");
            Console.WriteLine("The mod may not work, or may change settings the new version uses differently.");
            Console.WriteLine("When a release of the mod for your version comes out, run this again to get it.");
            if (ignoreVersion) { Console.WriteLine("Installing anyway (--ignore-version).\n"); return; }
            if (!pauseAtEnd) throw new Fail("the game version does not match the mod; add --ignore-version to install anyway");
            Console.Write("Are you sure you want to install it anyway? Type y for yes, or press Enter to stop: ");
            var a = (Console.ReadLine() ?? "").Trim().ToLowerInvariant();
            Console.WriteLine();
            if (a != "y" && a != "yes") throw new Fail("stopped; nothing was changed");
        }

        // ----- state

        static string Sha256(string path)
        {
            using (var f = File.OpenRead(path)) using (var h = SHA256.Create())
                return BitConverter.ToString(h.ComputeHash(f)).Replace("-", "").ToLowerInvariant();
        }

        static Dictionary<string, string> ReadState(string game)
        {
            var p = Path.Combine(game, "data.pack.modinfo");
            var d = new Dictionary<string, string>();
            if (!File.Exists(p)) return null;
            foreach (var l in File.ReadAllLines(p))
            {
                int eq = l.IndexOf('=');
                if (eq > 0) d[l.Substring(0, eq).Trim()] = l.Substring(eq + 1).Trim();
            }
            return d;
        }

        static void WriteState(string game, string orig, string installed, string mods)
        {
            File.WriteAllText(Path.Combine(game, "data.pack.modinfo"),
                "# Written by the Dirt Town mod tools. data.pack.orig is the game's own data.pack.\n" +
                $"orig_sha256 = {orig}\ninstalled_sha256 = {installed}\nmods = {mods}\nby = DirtTownModInstaller\n" +
                $"when = {DateTime.Now:yyyy-MM-dd HH:mm:ss}\n");
        }

        static void CheckNotRunning()
        {
            while (Process.GetProcessesByName("dirttown").Length > 0)
            {
                if (!pauseAtEnd) throw new Fail("Dirt Town is running; close it first");
                Console.Write("Dirt Town is running. Close it, then press Enter (or type q to quit): ");
                if ((Console.ReadLine() ?? "q").Trim().ToLowerInvariant() == "q") throw new Fail("Dirt Town is still running");
            }
        }

        // Makes sure data.pack.orig holds the game's own pack and returns its hash.
        static string EnsureOriginal(string game)
        {
            string pack = Path.Combine(game, "data.pack"), orig = pack + ".orig";
            var state = ReadState(game);
            Console.WriteLine("Checking the game files (this takes a few seconds)...");
            string cur = Sha256(pack);
            if (!File.Exists(orig))
            {
                if (state != null && state.TryGetValue("installed_sha256", out var inst) && inst == cur && inst != (state.TryGetValue("orig_sha256", out var o) ? o : ""))
                    throw new Fail("data.pack has mods in it but data.pack.orig is missing. In Steam, use Dirt Town > Properties > " +
                                   "Installed Files > Verify integrity of game files, then run this again.");
                using (var f = File.OpenRead(pack)) Pack.ReadIndex(f);  // must be a valid pack
                Console.WriteLine("Backing up the original data.pack as data.pack.orig...");
                File.Copy(pack, orig + ".tmp", true);
                if (Sha256(orig + ".tmp") != cur) throw new Fail("the backup copy does not match; is the disk full?");
                File.Move(orig + ".tmp", orig);
                return cur;
            }
            string origSha = Sha256(orig);
            if (cur == origSha) return origSha;
            if (state != null && state.TryGetValue("installed_sha256", out var installed) && installed == cur)
                return origSha;                                       // our own earlier install
            if (state == null)
                throw new Fail("data.pack and data.pack.orig differ and there is no record of how. In Steam, use Dirt Town > " +
                               "Properties > Installed Files > Verify integrity of game files, then run this again.");
            // data.pack is neither the original nor what we installed: Steam updated the game.
            Console.WriteLine("Dirt Town has been updated since the mods were last installed; using the new files as the original.");
            using (var f = File.OpenRead(pack)) Pack.ReadIndex(f);
            File.Copy(pack, orig + ".tmp", true);
            if (Sha256(orig + ".tmp") != cur) throw new Fail("the backup copy does not match; is the disk full?");
            File.Delete(orig);
            File.Move(orig + ".tmp", orig);
            return cur;
        }

        // ----- actions

        static void Install(string game, List<Patch> patches)
        {
            if (patches.Count == 0) throw new Fail("this installer has no mod in it, and no .dtpatch files are next to it");
            CheckGameVersion(game, patches);
            CheckNotRunning();
            string pack = Path.Combine(game, "data.pack"), orig = pack + ".orig", tmp = pack + ".new";
            string origSha = EnsureOriginal(game);
            var changed = new Dictionary<string, byte[]>(StringComparer.Ordinal);
            using (var src = File.OpenRead(orig))
            {
                var entries = Pack.ReadIndex(src);
                var byName = entries.ToDictionary(e => e.Name);
                var touchedBy = new Dictionary<string, string>();
                foreach (var p in patches)
                {
                    Console.WriteLine($"Applying {p.Name}...");
                    foreach (var (file, ops) in p.Files)
                    {
                        if (touchedBy.TryGetValue(file, out var other))
                            Console.WriteLine($"  note: {file} is also changed by {other}; {p.Name} is applied on top");
                        touchedBy[file] = p.Name;
                        foreach (var o in ops) Console.WriteLine("  " + Describe(file, o));
                        if (ops.Any(o => o.Kind == "replace"))
                        {
                            var from = Path.Combine(Path.GetDirectoryName(p.Path), p.Name + "-files", file.Replace('/', '\\'));
                            if (!File.Exists(from)) throw new Fail($"{p.Name}: missing {from}");
                            changed[file] = File.ReadAllBytes(from);
                            continue;
                        }
                        byte[] current = changed.TryGetValue(file, out var c) ? c :
                            byName.TryGetValue(file, out var e) ? Pack.Content(src, e) : throw new Fail($"{p.Name}: the game has no file {file}");
                        if (file.EndsWith(".mesh"))
                        {
                            changed[file] = Patch.ApplyMesh(current, ops, Console.WriteLine);
                            string far = file.Substring(0, file.Length - 5) + ".coarse";
                            byte[] oldFar = changed.TryGetValue(far, out var cf) ? cf : byName.TryGetValue(far, out var ef) ? Pack.Content(src, ef) : null;
                            var stamped = oldFar == null ? null : Patch.RestampCoarse(oldFar, current, changed[file]);
                            if (stamped != null) changed[far] = stamped;
                            continue;
                        }
                        var text = new UTF8Encoding(false).GetString(current);
                        changed[file] = new UTF8Encoding(false).GetBytes(Patch.Apply(text, ops, Console.WriteLine));
                    }
                }
                Console.WriteLine("Writing the new data.pack...");
                Pack.Write(tmp, src, entries, changed);
                Console.WriteLine("Checking it...");
                using (var chk = File.OpenRead(tmp))
                {
                    var outEntries = Pack.ReadIndex(chk);
                    var outNames = new HashSet<string>(outEntries.Select(x => x.Name));
                    if (entries.Any(x => !outNames.Contains(x.Name))) throw new Fail("the new data.pack is missing files");
                    foreach (var oe in outEntries)
                    {
                        if (changed.TryGetValue(oe.Name, out var want))
                        {
                            if (!Pack.Content(chk, oe).SequenceEqual(want)) throw new Fail($"{oe.Name} did not write correctly");
                        }
                        else if (!Pack.Stored(chk, oe).SequenceEqual(Pack.Stored(src, byName[oe.Name])))
                            throw new Fail($"{oe.Name} did not copy correctly");
                    }
                }
            }
            File.Copy(tmp, pack, true);
            File.Delete(tmp);
            string newSha = Sha256(pack);
            WriteState(game, origSha, newSha, string.Join(", ", patches.Select(p => p.Version != null ? $"{p.Name} {p.Version}" : p.Name)));
            Console.WriteLine($"\nDone: {patches.Count} mod(s) installed. Start Dirt Town as usual.");
            Console.WriteLine("To remove them, run this again and choose 2, or verify the game files in Steam.");
        }

        static string Describe(string file, Op o)
        {
            switch (o.Kind)
            {
                case "set":
                    return $"{file} {o.Table}{(o.Where != null ? $" ({o.Where})" : "")} {o.Key}: " +
                           (o.Expect != null ? $"{o.Expect} -> " : "") + o.Value;
                case "node":
                    return $"{file} part {o.Table} {o.Key}: " + (o.Expect != null ? $"{o.Expect} -> " : "") + o.Value;
                case "append":
                    var tables = o.Lines.Select(l => l.Trim()).Where(l => l.StartsWith("[")).ToList();
                    return $"{file}: adds " + (tables.Count > 0 ? string.Join(", ", tables) : $"{o.Lines.Count} line(s)");
                default:
                    return $"{file}: replaced with the mod's own file";
            }
        }

        static void Restore(string game)
        {
            CheckNotRunning();
            string pack = Path.Combine(game, "data.pack"), orig = pack + ".orig";
            if (!File.Exists(orig)) { Console.WriteLine("No data.pack.orig: the mods were never installed by this tool. Nothing to do."); return; }
            var state = ReadState(game);
            Console.WriteLine("Checking the game files...");
            string cur = Sha256(pack), origSha = Sha256(orig);
            if (cur == origSha) { Console.WriteLine("The original game files are already in place."); return; }
            if (state == null || !state.TryGetValue("installed_sha256", out var inst) || inst != cur)
                throw new Fail("data.pack is not the one this tool installed (Steam may have updated it, which already " +
                               "removes the mods). To be sure, verify the game files in Steam.");
            File.Copy(orig, pack + ".new", true);
            if (Sha256(pack + ".new") != origSha) throw new Fail("the copy does not match; is the disk full?");
            File.Copy(pack + ".new", pack, true);
            File.Delete(pack + ".new");
            WriteState(game, origSha, origSha, "");
            Console.WriteLine("Done: the original game files are back. data.pack.orig is kept.");
        }
    }
}
