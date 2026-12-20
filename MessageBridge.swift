import AppKit
import Carbon

// Runs as an isolated, short-lived instance of the app, launched by the
// monitor. Neither the recipient nor the body is ever parsed as source code.
enum MessageBridge {
  private static let scriptSource = """
    on sendalert(theAddress, theBody)
        tell application "Messages"
            set myAccount to first account whose service type is iMessage and enabled is true
            set myRecipient to participant theAddress of myAccount
            send theBody to myRecipient
        end tell
        return "submitted"
    end sendalert
    """

  static func compileCheck() -> Bool {
    var error: NSDictionary?
    guard NSAppleScript(source: scriptSource)?.compileAndReturnError(&error) == true,
      let probe = NSAppleScript(
        source: """
          on sendalert(theAddress, theBody)
            if theAddress is "example.invalid" and theBody is "check" then return "submitted"
            return "failed"
          end sendalert
          """)
    else { return false }
    return invoke(probe, "example.invalid", "check") == "submitted"
  }

  private struct Settings: Decodable {
    let channel: String
    let imessage_to: String?
    let phone: String?
  }

  static func submit() -> String {
    let data = FileHandle.standardInput.readDataToEndOfFile()
    guard data.count < 4096,
      let input = try? JSONDecoder().decode([String: String].self, from: data),
      let address = input["to"], address.count <= 254,
      let settings = try? JSONDecoder().decode(
        Settings.self, from: Data(contentsOf: folder.appendingPathComponent("settings.json"))),
      settings.channel == "imessage", (settings.imessage_to ?? settings.phone) == address,
      address.range(
        of: #"\A(?:\+[1-9][0-9]{7,14}|[a-zA-Z0-9_.+%-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,63})\z"#,
        options: .regularExpression) != nil,
      let body = input["text"], body.count <= 250,
      !body.contains(where: { $0.isNewline }),
      ["SAUNA ON · ", "SAUNA HEATING · ", "SAUNA READY · ", "SAUNA OFF · ", "SAUNA TEST · "]
        .contains(
          where: body.hasPrefix),
      let script = NSAppleScript(source: scriptSource)
    else { return "invalid" }
    return invoke(script, address, body)
  }

  private static func invoke(_ script: NSAppleScript, _ address: String, _ body: String) -> String {
    let event = NSAppleEventDescriptor(
      eventClass: AEEventClass(kASAppleScriptSuite),
      eventID: AEEventID(kASSubroutineEvent),
      targetDescriptor: nil,
      returnID: AEReturnID(kAutoGenerateReturnID),
      transactionID: AETransactionID(kAnyTransactionID))
    event.setParam(
      NSAppleEventDescriptor(string: "sendalert"), forKeyword: AEKeyword(keyASSubroutineName))
    let args = NSAppleEventDescriptor.list()
    args.insert(NSAppleEventDescriptor(string: address), at: 1)
    args.insert(NSAppleEventDescriptor(string: body), at: 2)
    event.setParam(args, forKeyword: AEKeyword(keyDirectObject))
    var error: NSDictionary?
    let result = script.executeAppleEvent(event, error: &error)
    if error?[NSAppleScript.errorNumber] as? Int == -1743 { return "denied" }
    return result.stringValue == "submitted" && error == nil ? "submitted" : "failed"
  }
}
