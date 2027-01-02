// swift-tools-version: 5.9
import PackageDescription
let package = Package(name: "onepassword-picker", platforms: [.macOS(.v14)], targets: [
    .target(name: "PickerCore"),
    .executableTarget(name: "onepassword-picker", dependencies: ["PickerCore"]),
    .testTarget(name: "PickerTests", dependencies: ["PickerCore", "onepassword-picker"]),
])
