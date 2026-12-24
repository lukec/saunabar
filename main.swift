import AppKit
import Charts
import SwiftUI

let folder = FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent(
  "Library/Application Support/SaunaBar")
let amber = Color(red: 1, green: 0.70, blue: 0.39)
let mint = Color(red: 0.61, green: 0.84, blue: 0.74)
let ink = Color(red: 0.062, green: 0.115, blue: 0.108)
func moment(_ n: Double) -> Date { Date(timeIntervalSince1970: n) }
func degrees(_ x: Double) -> String { String(format: "%.0f°C", x) }

struct Forecast: Decodable {
  let text: String
  let basis: String
}
struct Reading: Decodable {
  let reported: Double
  let temp_c: Double
}
struct History: Decodable {
  let start, ended, peak_c, cost_cad: Double
  let initial_c, outdoor_c: Double?
  let runtime_seconds, run_count: Int?
}
struct StateFile: Decodable {
  var valid: Bool?
  var fault: Bool?
  var temp: Double?
  var phase: String?
  var target: Double?
  var start: Double?
  var duration: Double?
  var reported: Double?
  var checked: Double?
  var source: String?
  var pending_start: Bool?
  var api: Bool?
  var problem: String?
  var eta: Forecast?
  var trend: [Reading]?
  var history: [History]?
  var channel: String?
  var has_phone: Bool?
  var has_imessage: Bool?
  var alert_error: String?
  var receipt: String?
  var rate: Double?
  var heater_kw: Double?
  var duty: Double?
  var time_of_day: Bool?
  var active: Bool { phase == "active" }
  var fresh: Bool {
    let now = Date().timeIntervalSince1970
    return valid == true && now - (checked ?? 0) < 125
      && now - (reported ?? 0) < (phase == "idle" ? 600 : 121)
  }
  var phaseText: String {
    if !fresh { return "No live reading" }
    if fault == true { return "Check controller" }
    if active { return (temp ?? 0) > 80 ? "Above 80°C" : "In session" }
    return phase?.capitalized ?? "Waiting"
  }
  var when: String {
    guard let n = reported else { return "Waiting for a report" }
    let ago = max(0, Int(Date().timeIntervalSince1970 - n))
    return ago < 60 ? "Reported \(ago)s ago" : "Reported \(ago/60)m ago"
  }
}
final class Model: ObservableObject {
  @Published var info = StateFile()
  @Published var feedback = ""
  @Published var busy = false
  @Published var page = 0
  @Published var target = 85
  @Published var minutes = 60
  @Published var power = ""
  var polling = false
  var button: NSStatusBarButton?
  func read() {
    if let d = try? Data(contentsOf: folder.appendingPathComponent("status.json")),
      let state = try? JSONDecoder().decode(StateFile.self, from: d)
    {
      info = state
    }
    let f = info
    let symbol = f.fresh ? (f.active ? "flame.fill" : "thermometer.medium") : "thermometer.low"
    button?.image = NSImage(systemSymbolName: symbol, accessibilityDescription: "SaunaBar")
    button?.imagePosition = .imageLeading
    button?.title = f.fresh ? " " + degrees(f.temp ?? 0) : " ––"
    button?.toolTip = "SaunaBar · " + f.phaseText + " · " + f.when
  }
  func run(_ args: [String], values: [String: String]? = nil, silent: Bool = false) {
    if silent {
      polling = true
    } else {
      if busy { return }
      busy = true
      feedback = ""
    }
    DispatchQueue.global(qos: .userInitiated).async {
      let proc = Process()
      let out = Pipe()
      let input = Pipe()
      guard let python = Bundle.main.object(forInfoDictionaryKey: "SaunaBarPython") as? String
      else {
        DispatchQueue.main.async {
          self.feedback = "Reinstall SaunaBar to configure Python."
          self.busy = false
        }
        return
      }
      proc.executableURL = URL(fileURLWithPath: python)
      proc.arguments =
        [
          "-B",
          folder.appendingPathComponent(
            values == nil || args.first == "alerts" ? "sauna.py" : "cloud.py"
          ).path,
        ] + args
      proc.standardInput = input
      proc.standardOutput = out
      proc.standardError = out
      var msg = ""
      var ok = false
      do {
        try proc.run()
        if let values = values {
          try input.fileHandleForWriting.write(
            contentsOf: JSONSerialization.data(withJSONObject: values))
        }
        try input.fileHandleForWriting.close()
        let data = out.fileHandleForReading.readDataToEndOfFile()
        proc.waitUntilExit()
        ok = proc.terminationStatus == 0
        let result = String(decoding: data, as: UTF8.self).trimmingCharacters(
          in: .whitespacesAndNewlines)
        if values != nil || args.first == "alerts" || args.first == "power" || !ok {
          msg =
            result.count <= 180 && !result.contains("\n")
            ? result : "Could not confirm. Check the Nootka app."
        } else if args.first == "start" {
          msg = "Controller confirmed a new session."
        } else if args.first == "stop" {
          msg = "Controller confirmed idle."
        }
      } catch { msg = "Could not run the local tool." }
      let text = msg
      let success = ok
      DispatchQueue.main.async {
        if silent {
          self.polling = false
        } else {
          self.busy = false
          self.feedback = text
          if args.first == "start" && !success { self.page = 0 }
          if success && args.first == "alerts" && args.contains("--form") { self.page = 3 }
          if success && ["start", "stop", "sign-in", "reset"].contains(args.first ?? "") {
            self.page = 0
            self.run(["tick"], silent: true)
          }
        }
        self.read()
      }
    }
  }
}
struct Small: View {
  let name: String
  init(_ text: String) { name = text }
  var body: some View {
    Text(name.uppercased()).font(.system(size: 10, weight: .semibold)).tracking(1.5)
      .foregroundStyle(mint)
  }
}
final class LoginFields: ObservableObject {
  @Published var email = ""
  @Published var password = ""
  @Published var repeatPassword = ""
  @Published var code = ""
  @Published var reset = false
}
struct Login: View {
  @ObservedObject var model: Model
  @StateObject private var form = LoginFields()
  var body: some View {
    VStack(alignment: .leading, spacing: 14) {
      Text(form.reset ? "Reset and connect" : "Connect to Nootka").font(.title2.bold())
      Text("Use your Nootka account. SaunaBar stores the API session in Keychain.").foregroundStyle(
        .secondary)
      TextField("Email", text: $form.email)
      if form.reset {
        Text(
          "This changes your Nootka password and may sign out other devices. Request a code only if you want to reset it."
        ).foregroundStyle(amber)
        Button("Email me a reset code") { model.run(["send-code"], values: ["email": form.email]) }
          .disabled(form.email.isEmpty)
        SecureField("Six-digit email code", text: $form.code)
      }
      SecureField(form.reset ? "New password" : "Password", text: $form.password)
      if form.reset { SecureField("Confirm new password", text: $form.repeatPassword) }
      HStack {
        Button(form.reset ? "Reset password and connect" : "Sign in") {
          model.run(
            [form.reset ? "reset" : "sign-in"],
            values: ["email": form.email, "password": form.password, "code": form.code])
          form.password = ""
          form.repeatPassword = ""
          form.code = ""
        }.buttonStyle(.borderedProminent).tint(.teal)
          .disabled(
            form.email.isEmpty || form.password.isEmpty
              || (form.reset && (form.code.count != 6 || form.password != form.repeatPassword)))
        Spacer()
        Button(form.reset ? "Sign in instead" : "Reset by email…") {
          form.password = ""
          form.repeatPassword = ""
          form.code = ""
          form.reset.toggle()
          model.feedback = ""
        }.buttonStyle(.link)
      }
    }.textFieldStyle(.roundedBorder).disabled(model.busy)
  }
}
struct Trend: View {
  var items: [Reading]
  var body: some View {
    VStack(alignment: .leading, spacing: 9) {
      HStack {
        Small("Temperature")
        Spacer()
        if let top = items.map(\.temp_c).max() {
          Text("High " + degrees(top)).font(.caption).foregroundStyle(.secondary)
        }
      }
      if items.count > 1 {
        Chart(Array(items.enumerated()), id: \.offset) { _, p in
          LineMark(x: .value("Time", moment(p.reported)), y: .value("Celsius", p.temp_c))
            .foregroundStyle(mint).lineStyle(StrokeStyle(lineWidth: 2, lineCap: .round))
          PointMark(x: .value("Time", moment(p.reported)), y: .value("Celsius", p.temp_c))
            .foregroundStyle(mint).symbolSize(12)
        }.chartYScale(domain: .automatic(includesZero: false))
          .chartXAxis {
            AxisMarks(values: .automatic(desiredCount: 3)) { _ in
              AxisValueLabel(format: .dateTime.hour().minute())
            }
          }
          .chartYAxis { AxisMarks(values: .automatic(desiredCount: 3)) }
          .frame(height: 82)
      } else {
        Text("The chart appears after two readings.").foregroundStyle(.secondary).frame(height: 40)
      }
    }.padding(14).background(.white.opacity(0.05), in: RoundedRectangle(cornerRadius: 13))
  }
}
struct Panel: View {
  @ObservedObject var model: Model
  private var rating: Double { f.heater_kw ?? 9 }
  private var powerInput: String {
    model.power.trimmingCharacters(in: .whitespacesAndNewlines).replacingOccurrences(
      of: ",", with: ".")
  }
  var f: StateFile { model.info }
  var body: some View {
    VStack(alignment: .leading, spacing: 15) {
      HStack {
        Image(systemName: "water.waves").foregroundStyle(amber).font(.title2)
        Text("SaunaBar").font(.system(size: 16, weight: .semibold, design: .rounded))
        Spacer()
        if model.busy { ProgressView().controlSize(.small) }
        if model.page != 0 {
          Button("Back") {
            model.page = [5, 6].contains(model.page) ? 3 : 0
            model.feedback = ""
          }.disabled(model.busy)
        } else {
          Button {
            model.run(["tick"])
          } label: {
            Image(systemName: "arrow.clockwise")
          }.help("Refresh").disabled(model.busy)
          Button {
            model.page = 3
            model.feedback = ""
          } label: {
            Image(systemName: "gearshape")
          }.help("Settings and alerts")
        }
      }.buttonStyle(.plain)
      switch model.page {
      case 1: Login(model: model)
      case 2: confirm
      case 3: settings
      case 4: history
      case 5: AlertSettings(model: model)
      case 6: AppleHomeView()
      default: dashboard
      }
      if !model.feedback.isEmpty {
        Text(model.feedback).font(.callout).foregroundStyle(amber).fixedSize(
          horizontal: false, vertical: true)
      }
    }.frame(width: 310, alignment: .leading).padding(20)
      .background(
        LinearGradient(
          colors: [Color(red: 0.11, green: 0.20, blue: 0.18), ink], startPoint: .topLeading,
          endPoint: .bottomTrailing)
      )
      .foregroundStyle(Color.white).tint(mint).preferredColorScheme(.dark)
  }
  var dashboard: some View {
    VStack(alignment: .leading, spacing: 14) {
      HStack(alignment: .center) {
        Text(f.temp.map(degrees) ?? "—").font(.system(size: 52, weight: .medium, design: .rounded))
          .monospacedDigit()
          .foregroundStyle(!f.fresh ? Color.gray : f.active ? amber : .white)
        Spacer()
        VStack(alignment: .trailing, spacing: 5) {
          Text(f.phaseText).font(.headline).foregroundStyle(f.active || !f.fresh ? amber : mint)
          Text(f.when).font(.caption).foregroundStyle(.secondary)
        }
      }
      if f.fresh && f.active {
        if let eta = f.eta { Text(eta.text).foregroundStyle(amber).font(.headline) }
        let remaining = Int(
          ceil(((f.start ?? 0) + (f.duration ?? 0) - Date().timeIntervalSince1970) / 60))
        Text("\(max(0,remaining)) min left  ·  Target " + degrees(f.target ?? 0)).foregroundStyle(
          .secondary)
      }
      if f.pending_start == true {
        Text("Start requested. Waiting for the controller.").foregroundStyle(amber)
      }
      Trend(items: f.trend ?? [])
      if f.api == true {
        if f.phase == "idle" && f.fresh && f.fault != true && f.pending_start != true {
          Button {
            model.page = 2
            model.feedback = ""
          } label: {
            Label("Start a session…", systemImage: "flame").frame(maxWidth: .infinity)
          }
          .buttonStyle(.borderedProminent).controlSize(.large).tint(.teal).disabled(model.busy)
        } else if f.active || f.phase == "scheduled" || !f.fresh || f.pending_start == true {
          Button {
            model.run(["stop"])
          } label: {
            Text("Stop session").frame(maxWidth: .infinity)
          }.buttonStyle(.borderedProminent).tint(.red).controlSize(.large).disabled(model.busy)
        }
      } else {
        Text(f.problem ?? "Waiting for a direct connection.").foregroundStyle(.secondary).font(
          .callout
        ).fixedSize(horizontal: false, vertical: true)
        if f.active || f.pending_start == true {
          Button("Try to stop session") { model.run(["stop"]) }.tint(.red).disabled(model.busy)
          Text("Offline. Check the heater directly if stop is unconfirmed.").foregroundStyle(amber)
        }
        Button {
          model.page = 1
          model.feedback = ""
        } label: {
          Text("Connect to Nootka…").frame(maxWidth: .infinity)
        }
        .buttonStyle(.borderedProminent).controlSize(.large).tint(.teal)
      }
      if let err = f.alert_error { Text(err).font(.caption).foregroundStyle(amber) }
      HStack {
        Label(
          f.api == true ? "Direct API" : "Disconnected",
          systemImage: "antenna.radiowaves.left.and.right")
        Spacer()
        Button("Visits ›") {
          model.page = 4
          model.feedback = ""
        }.buttonStyle(.plain)
      }.font(.callout).foregroundStyle(mint)
    }
  }
  var confirm: some View {
    VStack(alignment: .leading, spacing: 18) {
      Small("New session")
      Stepper("Target  ·  \(model.target)°C", value: $model.target, in: 30...90, step: 5)
      Stepper("Duration  ·  \(model.minutes) min", value: $model.minutes, in: 15...60, step: 5)
      Text("Check the sauna and heater are clear before starting. Heating begins immediately.")
        .foregroundStyle(amber)
      Button("Start heating now") {
        model.run(["start", String(model.target), String(model.minutes)])
      }
      .buttonStyle(.borderedProminent).tint(.orange)
      .disabled(model.busy || !f.fresh || f.api != true || f.phase != "idle" || f.fault == true)
    }
  }
  var settings: some View {
    VStack(alignment: .leading, spacing: 14) {
      Small("Phone alerts")
      Button {
        model.page = 5
        model.feedback = ""
      } label: {
        HStack {
          Image(systemName: "message")
          Text("Delivery")
          Spacer()
          Text(f.channel == "twilio" ? "Twilio SMS" : f.channel == "imessage" ? "iMessage" : "Off")
            .foregroundStyle(mint)
          Image(systemName: "chevron.right").font(.caption)
        }.padding(10).background(.white.opacity(0.06), in: RoundedRectangle(cornerRadius: 10))
      }.buttonStyle(.plain)
      Text(
        "After two minutes, every five minutes while warming, once at 80°C with warm-up time, and at shutoff."
      ).font(
        .callout
      ).foregroundStyle(.secondary)
      if let r = f.receipt { Text("Last alert · " + r).foregroundStyle(mint) }
      Button {
        model.page = 6
        model.feedback = ""
      } label: {
        HStack {
          Image(systemName: "house")
          Text("Apple Home")
          Spacer()
          Text("Siri").foregroundStyle(mint)
          Image(systemName: "chevron.right").font(.caption)
        }.padding(10).background(.white.opacity(0.06), in: RoundedRectangle(cornerRadius: 10))
      }.buttonStyle(.plain)
      Divider()
      Small("Energy estimate")
      HStack {
        Text("Heater rating")
        Spacer()
        TextField("9", text: $model.power).textFieldStyle(.roundedBorder)
          .multilineTextAlignment(.trailing).frame(width: 58)
          .accessibilityLabel("Heater rating in kilowatts")
        Text("kW")
        Button("Save") { model.run(["power", powerInput]) }
          .disabled(powerInput.isEmpty || Double(powerInput) == rating)
      }
      .onAppear { model.power = String(format: "%g", rating) }
      .onChange(of: rating) { _, new in model.power = String(format: "%g", new) }
      let duty = f.duty ?? 0.8
      let price = f.rate ?? 0.1408
      Text(
        String(
          format: "%.0f%% duty  ·  %.2f¢/kWh  ·  ~CA$%.2f/hr", duty * 100, price * 100,
          rating * duty * price)
      )
      .font(.callout).foregroundStyle(mint)
      Toggle(
        "BC Hydro time-of-day pricing",
        isOn: Binding(
          get: { f.time_of_day == true }, set: { model.run([$0 ? "peak-on" : "peak-off"]) })
      ).toggleStyle(.switch)
      Text(
        "Estimates only. New sessions use the saved rating. Time-of-day pricing adds 5¢/kWh from 4–9 pm and subtracts 5¢ from 11 pm–7 am."
      )
      .font(.callout).foregroundStyle(.secondary)
      Divider()
      Button("Connect to Nootka…") {
        model.page = 1
        model.feedback = ""
      }
      HStack {
        Button("Local data") { NSWorkspace.shared.open(folder) }
        Spacer()
        Button("Quit menu bar") { NSApp.terminate(nil) }
      }
    }.disabled(model.busy)
  }
  var history: some View {
    VStack(alignment: .leading, spacing: 12) {
      Small("Recent visits")
      if (f.history ?? []).isEmpty {
        Text("No completed visits yet.").foregroundStyle(.secondary)
      }
      ForEach(f.history ?? [], id: \.start) { row in
        HStack {
          VStack(alignment: .leading) {
            Text(moment(row.start).formatted(date: .abbreviated, time: .shortened)).font(.headline)
            let seconds = row.runtime_seconds ?? Int(row.ended - row.start)
            let runs = row.run_count ?? 1
            Text("\(seconds/60)m \(seconds%60)s on  ·  Peak " + degrees(row.peak_c))
              .foregroundStyle(.secondary)
            if let cabin = row.initial_c, let outside = row.outdoor_c {
              Text("Start  \(degrees(cabin)) inside  ·  \(degrees(outside)) outside")
                .font(.caption).foregroundStyle(.secondary)
            }
            if runs > 1 {
              let pause = Int(row.ended - row.start) - seconds
              Text("\(runs) runs  ·  \(pause/60)m \(pause%60)s off")
                .font(.caption).foregroundStyle(.secondary)
            }
          }
          Spacer()
          Text(
            row.cost_cad < 0.1
              ? String(format: "%.1f¢", row.cost_cad * 100)
              : String(format: "CA$%.2f", row.cost_cad)
          ).foregroundStyle(amber)
        }
      }
      if f.history?.contains(where: { $0.outdoor_c != nil }) == true {
        Link(
          "Outdoor estimates by Open-Meteo", destination: URL(string: "https://open-meteo.com/")!
        )
        .font(.caption).foregroundStyle(mint)
      }
    }
  }
}
final class Agent: NSObject, NSApplicationDelegate, NSPopoverDelegate {
  let model = Model(), pop = NSPopover()
  var item: NSStatusItem!
  func applicationDidFinishLaunching(_ notification: Notification) {
    item = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
    model.button = item.button
    item.button?.target = self
    item.button?.action = #selector(toggle)
    pop.behavior = .transient
    pop.delegate = self
    let host = NSHostingController(rootView: Panel(model: model))
    host.sizingOptions = [.preferredContentSize]
    pop.contentViewController = host
    model.read()
    Timer.scheduledTimer(withTimeInterval: 5, repeats: true) { [weak self] _ in self?.model.read() }
  }
  func popoverDidClose(_ notification: Notification) {
    model.page = 0
    model.feedback = ""
  }
  @objc func toggle() {
    guard let b = item.button else { return }
    if pop.isShown {
      pop.performClose(nil)
      return
    }
    NSApp.activate(ignoringOtherApps: true)
    model.read()
    pop.show(relativeTo: b.bounds, of: b, preferredEdge: .minY)
    pop.contentViewController?.view.window?.makeKey()
  }
  func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool
  {
    if !pop.isShown { toggle() }
    return true
  }
}
if CommandLine.arguments.dropFirst().first == "--apple-home-service" {
  // Keep the signed app responsible for its Node child so that macOS can
  // attribute local network permission to SaunaBar, independently of the UI.
  guard CommandLine.arguments.count == 3 else { exit(2) }
  let node = CommandLine.arguments[2]
  guard node.hasPrefix("/"), URL(fileURLWithPath: node).lastPathComponent == "node"
  else { exit(2) }
  let service = Process()
  // The accessory exits on EOF even if launchd kills this process during an update.
  service.standardInput = Pipe()
  service.executableURL = URL(fileURLWithPath: node)
  service.arguments = [folder.appendingPathComponent("AppleHome/server.js").path]
  service.environment = [
    "HOME": FileManager.default.homeDirectoryForCurrentUser.path, "PATH": "/usr/bin:/bin",
  ]
  do { try service.run() } catch { exit(1) }
  service.waitUntilExit()
  exit(service.terminationStatus)
}
if CommandLine.arguments.dropFirst().first == "--deliver-imessage" {
  print(MessageBridge.submit())
  exit(0)
}
if CommandLine.arguments.dropFirst().first == "--check-bridge" {
  exit(MessageBridge.compileCheck() ? 0 : 1)
}
let app = NSApplication.shared
let delegate = Agent()
app.setActivationPolicy(.accessory)
app.delegate = delegate
app.run()
