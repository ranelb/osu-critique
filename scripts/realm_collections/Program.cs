// Read-only dump of osu!lazer collections from a COPY of client.realm.
//   dotnet run -- <copy-of-client.realm> <out-dir> [schema-version]
// Writes <out-dir>/<collection name>.json as {"name": ..., "md5s": [...]}.
// Never point this at the live client.realm: scripts/export_collection.py copies
// the file first and refuses a path inside the lazer data directory.
using System.Text.Json;
using Realms;

var cfg = new RealmConfiguration(args[0])
{
    IsDynamic = true,
    IsReadOnly = true,
    SchemaVersion = args.Length > 2 ? ulong.Parse(args[2]) : 0,
};
Directory.CreateDirectory(args[1]);
using var realm = Realm.GetInstance(cfg);
foreach (var coll in realm.DynamicApi.All("BeatmapCollection"))
{
    var name = coll.DynamicApi.Get<string>("Name");
    var md5s = coll.DynamicApi.GetList<string>("BeatmapMD5Hashes").ToList();
    var safe = string.Concat(name.Select(c => char.IsLetterOrDigit(c) || c is '-' or '_' ? c : '_'));
    File.WriteAllText(Path.Combine(args[1], safe + ".json"),
        JsonSerializer.Serialize(new { name, md5s }));
    Console.Error.WriteLine($"{name}\t{md5s.Count}");
}
