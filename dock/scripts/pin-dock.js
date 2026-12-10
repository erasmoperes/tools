// Run with macOS JavaScript for Automation. Keep existing preference objects,
// including bookmarks and Dock spacers, in their original Foundation types.
ObjC.import("Foundation");

function run(paths) {
    const domain = $("com.apple.dock");
    const prefs = $.NSUserDefaults.alloc.initWithSuiteName(domain);
    const key = $("persistent-apps");
    const names = ["Dock Reset", "Dock Sweep"];
    const ids = ["io.github.erasmoperes.DockReset", "local.adrofa.DockSweep"];
    if (paths.length !== names.length) throw Error("Expected two application paths");

    function field(dict, name) {
        if (!dict || dict.isNil() || !dict.isKindOfClass($.NSDictionary)) return null;
        const value = dict.objectForKey($(name));
        return value.isNil() ? null : value;
    }
    function appPath(tile) {
        const data = field(field(field(tile, "tile-data"), "file-data"), "_CFURLString");
        if (!data || !data.isKindOfClass($.NSString)) return "";
        const raw = ObjC.unwrap(data);
        if (raw.startsWith("/")) return raw.replace(/\/+$/, "");
        const url = $.NSURL.URLWithString(data);
        return url.isNil() || !url.isFileURL ? "" : ObjC.unwrap(url.path);
    }
    function matches(path, index) {
        if (path === paths[index]) return true;
        if (path !== "/Applications/" + names[index] + ".app") return false;
        const bundle = $.NSBundle.bundleWithPath($(path));
        if (bundle.isNil()) return false;
        const id = ObjC.unwrap(bundle.bundleIdentifier);
        if (id === ids[index]) return true;
        // Earlier Dock Reset was an AppleScript applet without a bundle ID.
        return index === 0 && !id &&
            ObjC.unwrap(bundle.objectForInfoDictionaryKey($("CFBundleName"))) === "Dock Reset" &&
            ObjC.unwrap(bundle.objectForInfoDictionaryKey($("CFBundleExecutable"))) === "applet";
    }
    function newTile(index) {
        const url = $.NSURL.fileURLWithPathIsDirectory($(paths[index]), true);
        return $({"tile-type":"file-tile", "tile-data":{
            "file-data":{"_CFURLString":ObjC.unwrap(url.absoluteString), "_CFURLStringType":15},
            "file-label":names[index], "bundle-identifier":ids[index], "file-type":1
        }});
    }

    function readTiles() {
        return prefs.objectForKey(key);
    }

    for (let attempt = 0; attempt < 3; attempt++) {
        if (!prefs.synchronize) throw Error("Cannot read Dock preferences");
        const current = readTiles();
        if (!current || current.isNil() || !current.isKindOfClass($.NSArray))
            throw Error("Open the Dock once, then run the installer again");
        const next = $.NSMutableArray.alloc.init;
        const existing = [];
        let position = null;
        for (let i = 0; i < current.count; i++) {
            const tile = current.objectAtIndex(i);
            const path = appPath(tile);
            const index = names.findIndex((_, n) => matches(path, n));
            if (index === -1) {
                next.addObject(tile);
            } else {
                if (position === null) position = Number(next.count);
                if (path === paths[index]) existing[index] = tile;
            }
        }
        if (position === null) position = Number(next.count);
        names.forEach((_, i) => next.insertObjectAtIndex(existing[i] || newTile(i), position + i));
        if (current.isEqualToArray(next)) return "unchanged";
        prefs.synchronize;
        const latest = readTiles();
        if (!latest || latest.isNil() || !current.isEqual(latest)) continue;
        prefs.setObjectForKey(next, key);
        if (!prefs.synchronize) throw Error("Cannot save Dock preferences");
        return "changed";
    }
    throw Error("Dock layout changed during installation. Run the installer again.");
}
