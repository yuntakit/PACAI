// swift-tools-version:5.9
import PackageDescription

let package = Package(
    name: "PACAI",
    platforms: [.macOS(.v14), .iOS(.v17)],
    products: [
        .library(name: "PACAI", targets: ["PACAI"]),
    ],
    targets: [
        .target(name: "PACAI", path: "sdk/swift/Sources/PACAI"),
        .testTarget(name: "PACAITests", dependencies: ["PACAI"], path: "sdk/swift/Tests/PACAITests"),
    ]
)
