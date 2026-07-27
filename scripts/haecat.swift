// haecat -- decode a HAE .hae (LZFSE-compressed) file and write the raw JSON
// bytes to stdout.
// Usage: haecat <file.hae> [more.hae ...]   (multiple files are concatenated
// with a newline between each decode result).
//
// Note: .hae is LZFSE, NOT gzip. macOS Compression.framework supports LZFSE
// natively (bvx block format), so no third-party library is needed.
// Build: swiftc -O haecat.swift -o haecat
import Foundation
import Compression

func decodeLZFSE(_ src: Data) -> Data? {
    if src.isEmpty { return nil }
    // Compressed payloads are small (hundreds of bytes to a few KB). Allocate
    // generously, and grow + retry if the buffer fills exactly.
    var cap = max(src.count * 64, 1 << 16)
    let maxCap = 1 << 26 // 64MB ceiling
    while true {
        let dst = UnsafeMutablePointer<UInt8>.allocate(capacity: cap)
        defer { dst.deallocate() }
        let n = src.withUnsafeBytes { (raw: UnsafeRawBufferPointer) -> Int in
            let sp = raw.bindMemory(to: UInt8.self).baseAddress!
            return compression_decode_buffer(dst, cap, sp, src.count, nil, COMPRESSION_LZFSE)
        }
        if n == 0 { return nil }
        if n < cap { return Data(bytes: dst, count: n) }
        // Buffer filled exactly = output may be truncated -> grow and retry.
        if cap >= maxCap { return Data(bytes: dst, count: n) }
        cap = min(cap * 4, maxCap)
    }
}

let args = Array(CommandLine.arguments.dropFirst())
if args.isEmpty {
    FileHandle.standardError.write("usage: haecat <file.hae> [more.hae ...]\n".data(using: .utf8)!)
    exit(2)
}
var exitCode: Int32 = 0
for path in args {
    guard let raw = FileManager.default.contents(atPath: path) else {
        FileHandle.standardError.write("ERR read \(path)\n".data(using: .utf8)!)
        exitCode = 1; continue
    }
    guard let out = decodeLZFSE(raw) else {
        FileHandle.standardError.write("ERR decode \(path)\n".data(using: .utf8)!)
        exitCode = 1; continue
    }
    FileHandle.standardOutput.write(out)
    FileHandle.standardOutput.write("\n".data(using: .utf8)!)
}
exit(exitCode)
