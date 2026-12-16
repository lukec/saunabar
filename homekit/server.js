'use strict';

process.umask(0o077);
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { execFile, execFileSync } = require('node:child_process');
const { promisify } = require('node:util');
const { randomBytes, randomInt } = require('node:crypto');
const { HAPStorage, AccessoryInfo, Categories, MDNSAdvertiser } = require('@homebridge/hap-nodejs');
const { create } = require('./accessory');

const root = path.join(os.homedir(), 'Library/Application Support/SaunaBar');
const dir = path.join(root, 'HomeKit');
const file = (name) => path.join(dir, name);
const run = promisify(execFile);
const remove = (name) => fs.rmSync(file(name), { force: true });
function write(name, content) {
  const tmp = file('.' + name + '.' + process.pid);
  fs.writeFileSync(tmp, content, { mode: 0o600 });
  fs.renameSync(tmp, file(name));
}
function read() {
  try {
    return JSON.parse(fs.readFileSync(path.join(root, 'status.json'), 'utf8'));
  } catch {
    return null;
  }
}

function lanAddress() {
  let primary;
  try {
    primary = execFileSync('/sbin/route', ['-n', 'get', 'default'], {
      encoding: 'utf8',
      timeout: 2000,
    }).match(/interface:\s*(en\d+)/)?.[1];
  } catch {
    /* Pick an active private LAN address below. */
  }
  const interfaces = os.networkInterfaces();
  const addresses = Object.keys(interfaces).filter((name) => /^en\d+$/.test(name));
  if (primary) addresses.unshift(primary);
  for (const name of addresses) {
    const match = interfaces[name]?.find(
      (item) =>
        item.family === 'IPv4' &&
        !item.internal &&
        /^(10\.|192\.168\.|172\.(1[6-9]|2\d|3[01])\.)/.test(item.address),
    );
    if (match) return match.address;
  }
  throw new Error('No private LAN');
}

function identity() {
  const name = 'identity.json';
  if (!fs.existsSync(file(name))) {
    const mac = randomBytes(6);
    mac[0] = (mac[0] | 2) & 0xfe;
    const username = mac.toString('hex').toUpperCase().match(/../g).join(':');
    let digits;
    do {
      digits = String(randomInt(100000000)).padStart(8, '0');
    } while (/^(\d)\1+$|^12345678$|^87654321$/.test(digits));
    const pincode = digits.slice(0, 3) + '-' + digits.slice(3, 5) + '-' + digits.slice(5);
    write(name, JSON.stringify({ username, pincode }));
  }
  return JSON.parse(fs.readFileSync(file(name), 'utf8'));
}

async function main() {
  fs.mkdirSync(dir, { recursive: true, mode: 0o700 });
  fs.chmodSync(dir, 0o700);
  HAPStorage.setCustomStoragePath(file('pairings'));
  const bind = lanAddress();
  const { username, pincode } = identity();
  let paired = Boolean(AccessoryInfo.load(username)?.paired());
  let online = false;
  let timer;
  remove('request');
  if (!paired) remove('allow-start');
  function allowed() {
    try {
      return paired && fs.readFileSync(file('allow-start'), 'utf8') === 'yes';
    } catch {
      return false;
    }
  }
  async function execute(action) {
    const issued = String(Date.now());
    if (action === 'stop') remove('request');
    else if (action === 'start' && allowed()) write('request', issued);
    else throw new Error('Disabled');
    try {
      // Arguments are fixed. The HomeKit process never handles cloud credentials.
      await run('/usr/bin/python3', ['-B', path.join(__dirname, 'control.py'), action, issued], {
        // Allow time for dispatch plus the 90-second read-only confirmation window.
        timeout: 130000,
        maxBuffer: 2048,
        env: { HOME: os.homedir(), PATH: '/usr/bin:/bin' },
      });
    } finally {
      if (action === 'start') remove('request');
    }
  }
  const { accessory, sync } = create({ id: username, read, paired: () => paired, allowed, execute });
  function update() {
    const v = sync();
    write(
      'health.json',
      JSON.stringify({
        online,
        paired,
        checked: Date.now() / 1000,
        ready: Boolean(v),
        starts: allowed(),
        temperature: v?.temp,
        active: v?.on,
      }),
    );
  }
  function pairing() {
    if (paired) remove('setup.json');
    else write('setup.json', JSON.stringify({ uri: accessory.setupURI(), code: pincode }));
    update();
  }
  accessory.on('identify', (_paired, done) => done());
  accessory.on('paired', () => {
    paired = true;
    remove('allow-start');
    pairing();
  });
  accessory.on('unpaired', () => {
    paired = false;
    remove('request');
    remove('allow-start');
    pairing();
  });
  accessory.on('advertised', () => {
    online = true;
    pairing();
  });
  let closing = false;
  async function shutdown(code) {
    if (closing) return;
    closing = true;
    clearInterval(timer);
    online = false;
    remove('request');
    update();
    await accessory.unpublish();
    process.exit(code);
  }
  process.once('SIGTERM', () => shutdown(0));
  process.once('SIGINT', () => shutdown(0));
  // Swift's Process creates a separate process group. Track its lifetime via
  // stdin so removal or replacement of the login item cannot orphan a server.
  process.stdin.once('end', () => shutdown(0));
  process.stdin.resume();
  update();
  await accessory.publish(
    {
      username,
      pincode,
      category: Categories.SWITCH,
      bind,
      port: 0,
      advertiser: MDNSAdvertiser.CIAO,
      addIdentifyingMaterial: false,
    },
    false,
  );
  let count = 0;
  timer = setInterval(() => {
    update();
    if (++count % 15 === 0 && lanAddress() !== bind) shutdown(1);
  }, 2000);
}

if (require.main === module) main().catch(() => process.exit(1));
