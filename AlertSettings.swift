import SwiftUI

final class AlertFields: ObservableObject {
  @Published var provider: String
  @Published var destination = ""
  @Published var sid = ""
  @Published var token = ""
  @Published var sender = ""
  @Published var changeCredentials = false
  init(_ provider: String) { self.provider = provider }
  func clear() {
    destination = ""
    sid = ""
    token = ""
    sender = ""
    changeCredentials = false
  }
}

struct AlertSettings: View {
  @ObservedObject var model: Model
  @StateObject private var form: AlertFields
  init(model: Model) {
    self.model = model
    _form = StateObject(wrappedValue: AlertFields(model.info.channel ?? "off"))
  }
  var imessage: Bool { form.provider == "imessage" }
  var twilio: Bool { form.provider == "twilio" }
  var savedDestination: Bool {
    imessage ? model.info.has_imessage == true : model.info.has_phone == true
  }
  var newKeys: Bool { twilio && (form.changeCredentials || model.info.has_phone != true) }
  var changed: Bool {
    form.provider != (model.info.channel ?? "off") || !form.destination.isEmpty || newKeys
  }
  var valid: Bool {
    if form.provider == "off" { return true }
    if !savedDestination && form.destination.isEmpty { return false }
    return !newKeys || (!form.sid.isEmpty && !form.token.isEmpty && !form.sender.isEmpty)
  }
  var body: some View {
    VStack(alignment: .leading, spacing: 12) {
      Small("Session alerts")
      Picker("Delivery", selection: $form.provider) {
        Text("Off").tag("off")
        Text("iMessage").tag("imessage")
        Text("Twilio SMS").tag("twilio")
      }.pickerStyle(.segmented).labelsHidden().onChange(of: form.provider) { _, _ in
        form.clear()
        model.feedback = ""
      }
      if form.provider == "off" {
        Text(
          "Keep recording sessions without sending messages. Saved destinations and credentials stay on this Mac."
        )
        .font(.callout).foregroundStyle(.secondary)
      } else {
        VStack(alignment: .leading, spacing: 6) {
          Text(imessage ? "Phone or Apple Account email" : "Recipient with country code").font(
            .headline)
          TextField(
            savedDestination
              ? "Leave blank to keep saved recipient"
              : (imessage ? "Phone with + or email" : "+ and country code"), text: $form.destination
          )
          if savedDestination && form.destination.isEmpty {
            Text("Using the saved destination.").font(.caption).foregroundStyle(mint)
          }
        }
        if twilio {
          if model.info.has_phone == true {
            Toggle("Replace Twilio credentials", isOn: $form.changeCredentials)
          }
          if newKeys {
            TextField("Account SID", text: $form.sid)
            SecureField("Auth Token", text: $form.token)
            TextField("Twilio sender (+ and country code)", text: $form.sender)
          }
          Text("Credentials are verified and saved in Keychain. Twilio messaging charges apply.")
            .font(.callout).foregroundStyle(.secondary)
        } else {
          Text(
            "Sign in to Messages on this Mac. Allow Automation when prompted. Texting yourself can be silent on your phone."
          )
          .font(.callout).foregroundStyle(.secondary)
        }
      }
      HStack {
        Button("Save") {
          var fields = ["to": form.destination]
          if newKeys {
            fields["sid"] = form.sid
            fields["token"] = form.token
            fields["sender"] = form.sender
          }
          model.run(["alerts", form.provider, "--form"], values: fields)
          form.token = ""
        }.buttonStyle(.borderedProminent).tint(.teal).disabled(!valid || !changed)
        if imessage || twilio {
          Spacer()
          Button("Send test message") { model.run(["alerts", "test"]) }
            .disabled(changed)
        }
      }
    }.textFieldStyle(.roundedBorder).disabled(model.busy)
      .fixedSize(horizontal: false, vertical: true)
      .onDisappear { form.clear() }
  }
}
