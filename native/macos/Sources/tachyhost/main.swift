import Foundation

// Stable TCC host. macOS keys an ad-hoc-signed app's Accessibility grant to its
// code hash, so this file should almost never change. All worker logic lives in
// libTachyKit.dylib, loaded at runtime from --kit PATH.

var kit: String? = nil
let argv = CommandLine.arguments
if let i = argv.firstIndex(of: "--kit"), i + 1 < argv.count { kit = argv[i + 1] }
guard let path = kit, let h = dlopen(path, RTLD_NOW) else {
    FileHandle.standardError.write(Data("tachyhost: cannot load --kit: \(String(cString: dlerror()))\n".utf8))
    exit(1)
}
typealias Entry = @convention(c) (Int32, UnsafeMutablePointer<UnsafeMutablePointer<CChar>?>) -> Int32
guard let sym = dlsym(h, "tachyhand_main") else { exit(1) }
let entry = unsafeBitCast(sym, to: Entry.self)
exit(entry(CommandLine.argc, CommandLine.unsafeArgv))
