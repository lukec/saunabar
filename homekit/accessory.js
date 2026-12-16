'use strict';

const {
  Accessory,
  Service,
  Characteristic: C,
  HapStatusError,
  HAPStatus,
  uuid,
} = require('@homebridge/hap-nodejs');

function reading(s, now = Date.now() / 1000) {
  if (
    !s ||
    s.api !== true ||
    s.valid !== true ||
    s.fault !== false ||
    !Number.isFinite(s.checked) ||
    now - s.checked >= 125 ||
    now - s.checked < -5 ||
    !Number.isFinite(s.reported) ||
    now - s.reported < -30 ||
    now - s.reported >= (s.phase === 'idle' ? 600 : 121) ||
    !Number.isFinite(s.temp) ||
    s.temp < -60 ||
    s.temp > 150 ||
    !['idle', 'active', 'scheduled', 'ended'].includes(s.phase)
  )
    return null;
  return {
    on: s.phase === 'active',
    temp: s.temp,
    phase: s.phase,
    pending: s.pending_start === true,
    reported: s.reported,
  };
}

function fault(code = HAPStatus.SERVICE_COMMUNICATION_FAILURE) {
  return new HapStatusError(code);
}

// HomeKit writes have a short response window. Never return success just
// because a request was accepted. The CLI continues to observe after timeout.
async function bounded(promise, timeout) {
  let timer;
  try {
    return await Promise.race([
      promise,
      new Promise((_, reject) => {
        timer = setTimeout(() => reject(fault(HAPStatus.OPERATION_TIMED_OUT)), timeout);
      }),
    ]);
  } finally {
    clearTimeout(timer);
  }
}

function create({ id, read, paired, allowed, execute, timeout = 8000 }) {
  const accessory = new Accessory('Sauna', uuid.generate('saunabar:' + id));
  accessory
    .getService(Service.AccessoryInformation)
    .setCharacteristic(C.Manufacturer, 'SaunaBar')
    .setCharacteristic(C.Model, 'SaunaBar')
    .setCharacteristic(C.SerialNumber, id.replaceAll(':', ''))
    .setCharacteristic(C.FirmwareRevision, require('./package.json').version);
  const session = accessory.addService(Service.Switch, 'Sauna');
  session.setPrimaryService();
  const sensor = accessory.addService(Service.TemperatureSensor, 'Sauna Temperature');
  const temperature = sensor.getCharacteristic(C.CurrentTemperature);
  temperature.setProps({ minValue: -60, maxValue: 150, minStep: 0.1 });
  const on = session.getCharacteristic(C.On);
  const status = sensor.getCharacteristic(C.StatusFault);
  const current = () => reading(read());
  const requireValue = () => {
    const v = current();
    if (!v) throw fault();
    return v;
  };
  const inflight = new Map();
  let lastOff;
  on.onGet(() => {
    const v = requireValue();
    if (v.pending || (inflight.has('stop') && !v.on)) throw fault(HAPStatus.RESOURCE_BUSY);
    return v.on;
  });
  temperature.onGet(() => requireValue().temp);

  async function write(value) {
    if (!paired()) throw fault(HAPStatus.INSUFFICIENT_PRIVILEGES);
    const action = value ? 'start' : 'stop';
    const v = current();
    if (value) {
      if (inflight.size || v?.pending) throw fault(HAPStatus.RESOURCE_BUSY);
      if (!v) throw fault();
      if (v.on) return; // Never extend a running timer.
      if (!allowed() || v.phase !== 'idle') throw fault(HAPStatus.NOT_ALLOWED_IN_CURRENT_STATE);
      lastOff = undefined;
    } else if (
      !inflight.size &&
      v?.phase === 'idle' &&
      !v.pending &&
      lastOff?.reported === v.reported &&
      performance.now() - lastOff.at < 5000
    ) {
      // Only coalesce a duplicate of our own freshly confirmed Off. A cached
      // idle sample could predate a start from another device.
      return;
    }
    let job = inflight.get(action);
    if (!job) {
      job = execute(action)
        .then(() => {
          const after = current();
          if (!after || after.on !== value || after.pending || (!value && after.phase !== 'idle'))
            throw fault();
          if (!value) lastOff = { reported: after.reported, at: performance.now() };
        })
        .finally(() => {
          inflight.delete(action);
          // Publish the observed transition even after Apple's write has timed out.
          sync();
        });
      inflight.set(action, job);
    }
    try {
      await bounded(job, timeout);
    } catch (err) {
      if (err instanceof HapStatusError) throw err;
      throw fault();
    }
  }

  on.onSet(async (value) => {
    if (![true, false, 1, 0].includes(value)) throw fault(HAPStatus.INVALID_VALUE_IN_REQUEST);
    await write(Boolean(value));
  });

  // updateValue publishes observed state without invoking any setter.
  function sync() {
    const v = current();
    status.updateValue(v ? C.StatusFault.NO_FAULT : C.StatusFault.GENERAL_FAULT);
    if (v) {
      temperature.updateValue(v.temp);
      if (v.on) lastOff = undefined;
      if (!v.pending && (v.on || !inflight.has('stop'))) on.updateValue(v.on);
    }
    return v;
  }
  sync();
  return { accessory, sync, on, temperature };
}

module.exports = { create, reading };
