import AppKit
import Darwin

enum SweepError: String, Error {
    case unavailable = "Эта версия Dock не поддерживает используемый способ очистки."
    case read = "Не удалось прочитать настройки Dock."
    case restore = "Не удалось вернуть показ недавних приложений. Его можно включить в настройках «Рабочий стол и Dock»."
}

func sweep() throws {
    // Use the same Dock service as the Desktop & Dock settings pane. Dock removes
    // recent tiles as a group and manages running applications independently.
    let framework = "/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices"
    guard let library = dlopen(framework, RTLD_LAZY) else { throw SweepError.unavailable }
    defer { dlclose(library) }
    guard let symbol = dlsym(library, "CoreDockSetPreferences") else { throw SweepError.unavailable }
    typealias SetDockPreferences = @convention(c) (CFDictionary) -> Void
    let setPreferences = unsafeBitCast(symbol, to: SetDockPreferences.self)
    let domain = "com.apple.dock" as CFString
    func showsRecents() throws -> Bool {
        guard CFPreferencesAppSynchronize(domain) else { throw SweepError.read }
        // macOS enables this setting by default when the key is absent.
        return (CFPreferencesCopyAppValue("show-recents" as CFString, domain) as? Bool) ?? true
    }
    guard try showsRecents() else { return }
    setPreferences(["showRecents": false] as CFDictionary)
    setPreferences(["showRecents": true] as CFDictionary)
    if try !showsRecents() {
        setPreferences(["showRecents": true] as CFDictionary)
        guard try showsRecents() else { throw SweepError.restore }
    }
}

do {
    try sweep()
} catch {
    NSApplication.shared.setActivationPolicy(.accessory)
    let alert = NSAlert()
    alert.messageText = "Dock Sweep"
    alert.informativeText = (error as? SweepError)?.rawValue ?? error.localizedDescription
    NSApplication.shared.activate(ignoringOtherApps: true)
    alert.runModal()
    exit(1)
}
