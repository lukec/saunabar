import AppKit
import Combine
import CoreImage
import CoreImage.CIFilterBuiltins
import Network
import SwiftUI

private let kit = folder.appendingPathComponent("HomeKit")
private struct HomeHealth: Decodable {
  let online, paired, ready, starts: Bool
  let checked: Double
}
private struct Pairing: Decodable {
  let uri, code: String
  var image: NSImage? {
    let filter = CIFilter.qrCodeGenerator()
    filter.message = Data(uri.utf8)
    filter.correctionLevel = "M"
    guard let qr = filter.outputImage?.transformed(by: CGAffineTransform(scaleX: 10, y: 10)),
      let cg = CIContext().createCGImage(qr, from: qr.extent)
    else { return nil }
    return NSImage(cgImage: cg, size: qr.extent.size)
  }
}
private final class HomeStatus: ObservableObject {
  @Published var health: HomeHealth?
  @Published var visible = false
  @Published var error = false
  @Published var found = false
  @Published var waiting = false
  private var browser: NWBrowser?
  private var began = Date()
  // A successful HAP publish does not guarantee that macOS permits LAN discovery.
  // Browse from the signed app so the owner can identify the permission prompt.
  func checkNetwork() {
    guard browser == nil else { return }
    began = Date()
    let b = NWBrowser(for: .bonjour(type: "_hap._tcp", domain: "local."), using: .tcp)
    browser = b
    b.browseResultsChangedHandler = { [weak self, weak b] results, _ in
      guard let self, let b, self.browser === b else { return }
      self.found = results.contains { result in
        guard case .service(let name, _, _, _) = result.endpoint else { return false }
        return name == "Sauna" && result.interfaces.contains { $0.type != .loopback }
      }
    }
    b.start(queue: .main)
  }
  func hide() {
    visible = false
    browser?.cancel()
    browser = nil
    found = false
    waiting = false
  }
  private let permission = kit.appendingPathComponent("allow-start")
  var setup: Pairing? {
    guard visible, health?.paired == false,
      let data = try? Data(contentsOf: kit.appendingPathComponent("setup.json"))
    else { return nil }
    return try? JSONDecoder().decode(Pairing.self, from: data)
  }
  var allowed: Bool { (try? String(contentsOf: permission, encoding: .utf8)) == "yes" }
  func refresh() {
    guard let data = try? Data(contentsOf: kit.appendingPathComponent("health.json")),
      let state = try? JSONDecoder().decode(HomeHealth.self, from: data),
      state.online, (0..<15).contains(Date().timeIntervalSince1970 - state.checked)
    else {
      health = nil
      visible = false
      return
    }
    if state.paired { visible = false }
    checkNetwork()
    waiting = !found && Date().timeIntervalSince(began) > 5
    health = state
  }
  func allow(_ enable: Bool) {
    refresh()
    do {
      if enable {
        guard health?.paired == true else {
          error = true
          return
        }
        try Data("yes".utf8).write(to: permission, options: .atomic)
      } else if FileManager.default.fileExists(atPath: permission.path) {
        try FileManager.default.removeItem(at: permission)
      }
      error = false
    } catch { self.error = true }
    refresh()
  }
}

struct AppleHomeView: View {
  @StateObject private var state = HomeStatus()
  private let clock = Timer.publish(every: 2, on: .main, in: .common).autoconnect()
  var body: some View {
    VStack(alignment: .leading, spacing: 12) {
      Label("Apple Home", systemImage: "house.fill").font(.title2.bold()).foregroundStyle(mint)
      if let health = state.health {
        Text(
          health.paired ? "Sauna is paired" : state.found ? "Ready to pair" : "Checking discovery…"
        ).font(.headline)
        if state.waiting {
          Text(
            "Sauna isn’t visible yet. Allow SaunaBar in System Settings → Privacy & Security → Local Network, then reopen this panel."
          ).font(.callout).foregroundStyle(amber)
        }
        if !health.ready {
          Text("Waiting for a fresh controller reading.").foregroundStyle(amber)
        }
        if health.paired {
          Text("Temperature and stop controls are available to your Home.").font(.callout)
        } else {
          Text(
            "On your iPhone, open Home → + → Add Accessory and scan the code on this Mac. Keep the accessory name Sauna."
          ).font(.callout)
          if let p = state.setup {
            VStack(spacing: 6) {
              if let image = p.image {
                Image(nsImage: image).interpolation(.none).resizable().frame(
                  width: 158, height: 158
                ).padding(18).background(.white)
              }
              Text(p.code).font(.title3.monospacedDigit()).textSelection(.enabled)
            }.frame(maxWidth: .infinity)
          }
          Button(state.visible ? "Hide pairing code" : "Show pairing code") {
            state.visible.toggle()
          }
          .buttonStyle(.borderedProminent).tint(.teal)
        }
        Divider()
        Toggle(
          "Allow starts from Apple Home",
          isOn: Binding(get: { state.allowed }, set: { state.allow($0) })
        )
        .toggleStyle(.switch).disabled(!health.paired)
        Text(
          health.paired
            ? "On starts a session at 85°C for 60 minutes. Home members, scenes and automations can also send this command. Check the sauna before every start."
            : "Starts stay disabled until you pair and enable them here."
        ).font(.callout).foregroundStyle(amber)
        if health.paired && health.starts {
          Text("“Hey Siri, turn on the sauna.”").foregroundStyle(mint)
        }
      } else {
        Text(
          "Apple Home is offline. Run make homekit from the SaunaBar checkout to install the optional accessory. It needs Node.js and a private local network."
        ).font(.callout)
        if state.allowed { Button("Disable Home starts") { state.allow(false) } }
      }
      if state.error {
        Text("Could not save the permission. Check the Mac.").foregroundStyle(amber)
      }
    }.fixedSize(horizontal: false, vertical: true)
      .onAppear { state.refresh() }
      .onReceive(clock) { _ in state.refresh() }
      .onDisappear { state.hide() }
  }
}
