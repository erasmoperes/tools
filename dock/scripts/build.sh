#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
version=1.2.0
mkdir -p dist
build=$(mktemp -d "${TMPDIR:-/tmp}/adrofa-build.XXXXXXXX")
trap 'rm -rf "$build"' EXIT
payload="$build/payload"
sweep="$payload/Dock Sweep.app"
reset="$payload/Dock Reset.app"
mkdir -p "$sweep/Contents/MacOS" "$sweep/Contents/Resources"
/usr/bin/osacompile -o "$reset" Sources/DockReset.applescript

make_icon() {
    local image=$1 output=$2 dir="$build/$3.iconset" size scale pixels suffix
    mkdir -p "$dir"
    for size in 16 32 128 256 512; do
        for scale in 1 2; do
            pixels=$((size * scale))
            suffix=""
            if [[ $scale == 2 ]]; then suffix="@2x"; fi
            /usr/bin/sips -z "$pixels" "$pixels" "$image" --out "$dir/icon_${size}x${size}${suffix}.png" >/dev/null
        done
    done
    /usr/bin/iconutil -c icns "$dir" -o "$output"
}

make_icon icons/dock-sweep.png "$sweep/Contents/Resources/Sweep.icns" sweep
make_icon icons/dock-reset.png "$reset/Contents/Resources/applet.icns" reset
rm -f "$reset/Contents/Resources/Assets.car"
for arch in arm64 x86_64; do
    xcrun swiftc -O -target "$arch-apple-macos13.0" Sources/DockSweep.swift -o "$build/sweep-$arch"
done
xcrun lipo -create "$build/sweep-arm64" "$build/sweep-x86_64" -output "$sweep/Contents/MacOS/DockSweep"

cp Sources/Sweep-Info.plist "$sweep/Contents/Info.plist"
for app in "$sweep" "$reset"; do
    plist="$app/Contents/Info.plist"
    /usr/bin/plutil -replace CFBundleShortVersionString -string "$version" "$plist"
    /usr/bin/plutil -replace CFBundleVersion -string 3 "$plist"
    /usr/bin/plutil -replace LSMinimumSystemVersion -string 13.0 "$plist"
    if [[ "$app" == "$reset" ]]; then
        /usr/bin/plutil -replace CFBundleIdentifier -string io.github.erasmoperes.DockReset "$plist"
        /usr/bin/plutil -replace NSAppleEventsUsageDescription -string 'Dock Reset uses System Events to move the Dock to the left and back to the bottom.' "$plist"
    fi
    /usr/bin/codesign --force --sign - "$app"
    /usr/bin/codesign --verify --strict --all-architectures "$app"
    archs=$(xcrun lipo -archs "$app/Contents/MacOS/$(/usr/bin/plutil -extract CFBundleExecutable raw "$plist")")
    [[ " $archs " == *" arm64 "* && " $archs " == *" x86_64 "* ]] || { echo "Unexpected architectures: $archs" >&2; exit 1; }
done
cp scripts/pin-dock.js "$payload/"
archive="dist/adrofa-tools-macos-universal.zip"
rm -f "$archive"
/usr/bin/ditto -c -k --norsrc --noextattr --noqtn "$payload" "$archive"
digest=$(/usr/bin/shasum -a 256 "$archive" | cut -d ' ' -f 1)
sed -e "s/@VERSION@/$version/g" -e "s/@SHA256@/$digest/g" scripts/install.sh.in > dist/install.sh
chmod 755 dist/install.sh
(cd dist && /usr/bin/shasum -a 256 adrofa-tools-macos-universal.zip install.sh > SHA256SUMS)
