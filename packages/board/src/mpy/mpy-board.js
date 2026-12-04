import { Serial } from '@blockcode/core';
/* inspired by https://github.com/arduino/micropython.js/blob/main/micropython.js */
import { sleepMs } from '@blockcode/utils';

import { ESP32BLESerial, SERVICE_UUID } from './ble-serial';

const CTRL_A = '\x01'; // raw repl
const CTRL_B = '\x02'; // exit raw repl
const CTRL_C = '\x03'; // ctrl-c
const CTRL_D = '\x04'; // reset (ctrl-d)
const CTRL_E = '\x05'; // paste mode (ctrl-e)
const CTRL_F = '\x06'; // safe boot (ctrl-f)

const CMD_CHUNK_SIZE = 512;
const CMD_CHUNK_SIZE_BLE = 256;
const FILE_CHUNK_SIZE = 80;
const FILE_CHUNK_SIZE_BLE = 32;
// const BAUD_RATE = 115200;
const BAUD_RATE = 460800;

// 重启后等待重连的最长时间及重试间隔
const RECONNECT_TIMEOUT = 5000;
const RECONNECT_INTERVAL = 500;

const encoder = new TextEncoder();
const decoder = new TextDecoder();

function fixLineBreak(str) {
  // https://stackoverflow.com/questions/4025760/python-file-write-creating-extra-carriage-return
  return str.replaceAll('\r\n', '\n');
}

function extract(str) {
  /**
   * Message ($msg) will come out following this template:
   * "OK${msg}\x04${err}\x04>"
   */
  return str.slice(2, -3);
}

export class MPYBoard {
  static fromPort(port) {
    const board = new MPYBoard();
    if (port._serial) {
      board._setSerial(port._serial);
    } else {
      board._setSerial(new Serial(port));
    }
    return board;
  }

  constructor() {
    this._serial = null;
    this._timeout = 5000;
    this._connected = false;
    this._baudRate = BAUD_RATE;
  }

  get timeout() {
    return this._timeout;
  }

  set timeout(timeout) {
    this._timeout = timeout;
  }

  get serial() {
    return this._serial;
  }

  get baudRate() {
    return this._baudRate;
  }

  _setSerial(serial) {
    this._serial = serial;
    this.serial.on('connect', () => (this._connected = true));
    this.serial.on('disconnect', () => (this._connected = false));
  }

  on(...args) {
    this.serial?.on(...args);
  }

  off(...args) {
    this.serial?.off(...args);
  }

  async requestPort(filters = []) {
    const port = await navigator.serial.requestPort({ filters });
    if (port._serial) {
      this._setSerial(port._serial);
    } else {
      this._setSerial(new Serial(port));
    }
  }

  async connect(options = {}) {
    this._options = options;
    this._baudRate = options.baudRate || BAUD_RATE;
    if (!this.serial) {
      throw new Error('No device specified');
    }
    try {
      await this.serial.open({
        ...options,
        baudRate: this.baudRate,
      });
    } catch (err) {
      if (err.name === 'InvalidStateError') {
        this._connected = true;
      } else {
        throw err;
      }
    }
  }

  async reconnect(savedInfo) {
    let retry = 0;
    for (let i = 0; i < 10; i++) {
      await sleepMs(500);
      const ports = await navigator.serial.getPorts();
      const port = ports.find((p) => {
        const info = p.getInfo();
        return info.usbVendorId === savedInfo.usbVendorId && info.usbProductId === savedInfo.usbProductId;
      });
      if (port) {
        if (port._serial) {
          this._setSerial(port._serial);
        } else {
          this._setSerial(new Serial(port));
        }
        try {
          await this.connect(this._options);
          if (retry++ > 1) return;
        } catch (err) {}
      }
    }
  }

  get connected() {
    return this._connected;
  }

  disconnect() {
    this._connected = false;
    return this.serial.close();
  }

  get deviceInfo() {
    return this.serial.getInfo();
  }

  setSignals(options) {
    this.serial.setSignals(options);
  }

  readUntil(ending, dataConsumer) {
    let timer;
    return new Promise((resolve, reject) => {
      let buff = '';
      const fn = (data) => {
        if (data) {
          buff += decoder.decode(data);
          dataConsumer?.(data);
        }
        if (buff.indexOf(ending) !== -1) {
          clearTimeout(timer);
          this.serial.off('data', fn);
          resolve(buff);
        }
      };

      timer = setTimeout(() => {
        this.serial.off('data', fn);
        if (this.connected) {
          reject(new Error('Timeout waiting for response'));
        }
      }, this.timeout);

      this.serial.on('data', fn);
    });
  }

  async writeAndReadUntil(cmd, expect, dataConsumer) {
    for (let i = 0; i < cmd.length; i += CMD_CHUNK_SIZE) {
      const data = cmd.slice(i, i + CMD_CHUNK_SIZE);
      await sleepMs(5);
      await this.serial.write(data);
    }
    let out;
    if (expect) {
      out = await this.readUntil(expect, dataConsumer);
    }
    await sleepMs(10);
    return out;
  }

  async getPrompt() {
    await sleepMs(150);
    await this.stop();
    await sleepMs(150);
    const out = await this.writeAndReadUntil(`\r${CTRL_C}${CTRL_B}`, '\r\n>>>');
    return out;
  }

  async enterRawRepl() {
    const out = await this.writeAndReadUntil(CTRL_A, 'raw REPL; CTRL-B to exit');
    return out;
  }

  async exitRawRepl() {
    const out = await this.writeAndReadUntil(CTRL_B, '\r\n>>>');
    return out;
  }

  async execRaw(cmd, dataConsumer) {
    await this.writeAndReadUntil(cmd);
    const out = await this.writeAndReadUntil(CTRL_D, `${CTRL_D}>`, dataConsumer);
    return out;
  }

  async execFile(fileContent, dataConsumer) {
    dataConsumer = dataConsumer || function () {};
    if (fileContent) {
      await this.enterRawRepl();
      const out = await this.execRaw(fileContent, dataConsumer);
      await this.exitRawRepl();
      return out;
    }
  }

  async run(code, dataConsumer) {
    dataConsumer = dataConsumer || function () {};
    return new Promise(async (resolve, reject) => {
      if (this.rejectRun) {
        this.rejectRun(new Error('re-run'));
        this.rejectRun = null;
      }
      this.rejectRun = reject;
      try {
        await this.enterRawRepl();
        const output = await this.execRaw(code || '#', dataConsumer);
        await this.exitRawRepl();
        return resolve(output);
      } catch (e) {
        reject(e);
        this.rejectRun = null;
      }
    });
  }

  async eval(code) {
    await this.serial.write(code);
  }

  async stop(force = false) {
    if (this.rejectRun) {
      this.rejectRun(new Error('pre stop'));
      this.rejectRun = null;
    }
    // Dismiss any data with ctrl-C
    await this.serial.write(CTRL_C);
    await sleepMs(50);
    await this.serial.write(CTRL_C);
    if (force) {
      await sleepMs(50);
      await this.serial.write(CTRL_C);
      await sleepMs(50);
      await this.serial.write(CTRL_C);
    }
  }

  async reset() {
    if (this.rejectRun) {
      this.rejectRun(new Error('pre reset'));
      this.rejectRun = null;
    }
    await this.stop(true);
    // Soft reboot
    await this.serial.write(CTRL_D);
  }

  async hardReset() {
    if (this.rejectRun) {
      this.rejectRun(new Error('pre reset'));
      this.rejectRun = null;
    }
    await this.stop();
    // Hardware reboot
    await this.enterRawRepl();
    await this.writeAndReadUntil('import time\ntime.sleep(0.5)\nimport machine\nmachine.reset()');
    await this.writeAndReadUntil(CTRL_D);
  }

  /**
   * fs functions
   */

  async exists(filePath) {
    filePath = filePath || '';
    let command = '';
    command += `try:\n`;
    command += `  f = open('${filePath}', 'r')\n`;
    command += `  print(1)\n`;
    command += `except OSError:\n`;
    command += `  print(0)\n`;
    await this.enterRawRepl();
    const output = await this.execRaw(command);
    await this.exitRawRepl();
    return output[2] == '1';
  }

  async listdir(folderPath) {
    folderPath = folderPath || '';
    let command = '';
    command += `import os\n`;
    command += `try:\n`;
    command += `  print(os.listdir('${folderPath}'))\n`;
    command += `except OSError:\n`;
    command += `  print([])\n`;
    await this.enterRawRepl();
    let output = await this.execRaw(command);
    await this.exitRawRepl();
    output = extract(output);
    // Convert text output to js array
    output = output.replace(/'/g, '"');
    return JSON.parse(output);
  }

  async mkdir(filePath) {
    if (filePath) {
      await this.enterRawRepl();
      const output = await this.execRaw(`import os\nos.mkdir('${filePath}')`);
      await this.exitRawRepl();
      return output;
    }
    throw new Error(`Path to file was not specified`);
  }

  async rmdir(filePath) {
    if (filePath) {
      let command = '';
      command += `import os\n`;
      command += `try:\n`;
      command += `  os.rmdir("${filePath}")\n`;
      command += `except OSError:\n`;
      command += `  print(0)\n`;
      await this.enterRawRepl();
      const output = await this.execRaw(command);
      await this.exitRawRepl();
      return output;
    }
    throw new Error(`Path to file was not specified`);
  }

  async remove(filePath) {
    if (filePath) {
      let command = '';
      command += `import os\n`;
      command += `try:\n`;
      command += `  os.remove("${filePath}")\n`;
      command += `except OSError:\n`;
      command += `  print(0)\n`;
      await this.enterRawRepl();
      const output = await this.execRaw(command);
      this.exitRawRepl();
      return output;
    }
    throw new Error(`Path to file was not specified`);
  }

  async rename(oldFilePath, newFilePath) {
    if (oldFilePath && newFilePath) {
      await this.enterRawRepl();
      const output = await this.execRaw(`import os\nos.rename('${oldFilePath}', '${newFilePath}')`);
      this.exitRawRepl();
      return output;
    }
    throw new Error(`Path to file was not specified`);
  }

  async cat(filePath) {
    if (filePath) {
      await this.enterRawRepl();
      let output = await this.execRaw(
        `with open('${filePath}','r') as f:\n while 1:\n  b=f.read(256)\n  if not b:break\n  print(b,end='')`,
      );
      await this.exitRawRepl();
      output = extract(output);
      return fixLineBreak(output);
    }
    throw new Error(`Path to file was not specified`);
  }

  async hash(filePath) {
    if (filePath) {
      let command = '';
      command += 'import os\n';
      command += 'import hashlib\n';
      command += 'import binascii\n';
      command += 'hash = hashlib.sha256()\n';
      command += `with open('${filePath}', 'rb') as f:\n`;
      command += '  while True:\n';
      command += `    c = f.read(${FILE_CHUNK_SIZE})\n`;
      command += '    if not c: break\n';
      command += '    hash.update(c)\n';
      command += 'print(binascii.hexlify(hash.digest()).decode())\n';
      await this.enterRawRepl();
      let output = await this.execRaw(command);
      await this.exitRawRepl();
      output = output.slice(2, output.indexOf('\n') - 1);
      return output;
    }
    throw new Error(`Path to file was not specified`);
  }

  async put(content, dest, progress = function () {}) {
    if (!dest) {
      throw new Error(`Must specify content and destination path`);
    }

    let contentUint8;
    if (typeof content === 'string') {
      contentUint8 = encoder.encode(fixLineBreak(content));
    } else if (content instanceof ArrayBuffer) {
      contentUint8 = new Uint8Array(content);
    } else if (content instanceof Uint8Array) {
      contentUint8 = content;
    } else {
      throw new Error(`${content} must string, Uint8Array or ArrayBuffer`);
    }

    // skip same file
    if (await this.exists(dest)) {
      const hashBuffer = await crypto.subtle.digest('SHA-256', contentUint8);
      const hash = Array.from(new Uint8Array(hashBuffer))
        .map((b) => b.toString(16).padStart(2, '0'))
        .join('');
      const result = await this.hash(dest);
      if (hash === result) {
        progress(100);
        return;
      }
    }
    let out = '';
    out += await this.enterRawRepl();
    // mkdir
    let destcomps = dest.split('/');
    destcomps.pop(); // remove filename
    if (destcomps.length > 0) {
      out += await this.execRaw(`import os`);
      const dirs = [];
      destcomps.reduce((path, dir) => {
        if (dir === '' || (path !== '' && path.at(-1) !== '/')) path += '/';
        path += dir;
        if (path !== '/') dirs.push(path);
        return path;
      }, '');
      for (const dir of dirs) {
        out += await this.execRaw(`os.mkdir('${dir}')`);
      }
    }
    // write file
    const hexArray = Array.from(contentUint8).map((c) => c.toString(16).padStart(2, '0'));
    out += await this.execRaw(`f=open('${dest}','w')\nw=f.write`);
    for (let i = 0; i < hexArray.length; i += FILE_CHUNK_SIZE) {
      // const bytes = hexArray.slice(i, i + FILE_CHUNK_SIZE).map((h) => `0x${h}`);
      // out += await this.execRaw(`w(bytes([${bytes.join(',')}]))`);
      const bytes = hexArray.slice(i, i + FILE_CHUNK_SIZE).map((h) => `\\x${h}`);
      out += await this.execRaw(`w(b"${bytes.join('')}")`);
      progress(parseInt(((i + FILE_CHUNK_SIZE) / hexArray.length) * 100));
    }
    out += await this.execRaw(`f.close()`);
    out += await this.exitRawRepl();
    progress(100);
    return out;
  }
}

export class ESP32BLEMPYBoard extends MPYBoard {
  static fromGATTServer(gattServer) {
    const board = new ESP32BLEMPYBoard();
    if (gattServer.device._serial) {
      board._setSerial(gattServer.device._serial);
    } else {
      const serial = new ESP32BLESerial(gattServer);
      board._setSerial(serial);
    }
    return board;
  }

  get type() {
    return 'ble';
  }

  requestPort() {
    return this.requestDevice();
  }

  requestDevice() {
    const filters = [{ services: [SERVICE_UUID] }];
    const optionalServices = [SERVICE_UUID];
    return navigator.bluetooth.requestDevice({ filters, optionalServices }).then(async (device) => {
      if (device._serial) {
        this._setSerial(device._serial);
      } else {
        const serial = new ESP32BLESerial(device.gatt);
        this._setSerial(serial);
      }
    });
  }

  reconnect() {
    return this.connect();
  }

  get connected() {
    return this.serial.server.connected;
  }

  async reset() {
    this.serial._manualDisconnect = true;
    await super.reset();
  }

  async writeAndReadUntil(cmd, expect, dataConsumer) {
    for (let i = 0; i < cmd.length; i += CMD_CHUNK_SIZE_BLE) {
      const data = cmd.slice(i, i + CMD_CHUNK_SIZE_BLE);
      await sleepMs(10);
      await this.serial.write(data);
    }
    let out;
    if (expect) {
      out = await this.readUntil(expect, dataConsumer);
    }
    await sleepMs(30);
    return out;
  }

  async put(content, dest, progress = function () {}) {
    if (!dest) {
      throw new Error(`Must specify content and destination path`);
    }

    let contentUint8;
    if (typeof content === 'string') {
      contentUint8 = encoder.encode(fixLineBreak(content));
    } else if (content instanceof ArrayBuffer) {
      contentUint8 = new Uint8Array(content);
    } else if (content instanceof Uint8Array) {
      contentUint8 = content;
    } else {
      throw new Error(`${content} must string, Uint8Array or ArrayBuffer`);
    }

    // skip same file
    if (await this.exists(dest)) {
      const hashBuffer = await crypto.subtle.digest('SHA-256', contentUint8);
      const hash = Array.from(new Uint8Array(hashBuffer))
        .map((b) => b.toString(16).padStart(2, '0'))
        .join('');
      const result = await this.hash(dest);
      if (hash === result) {
        progress(100);
        return;
      }
    }

    let out = '';
    out += await this.enterRawRepl();
    // mkdir
    let destcomps = dest.split('/');
    destcomps.pop(); // remove filename
    if (destcomps.length > 0) {
      out += await this.execRaw(`import os`);
      const dirs = [];
      destcomps.reduce((path, dir) => {
        if (dir === '' || (path !== '' && path.at(-1) !== '/')) path += '/';
        path += dir;
        if (path !== '/') dirs.push(path);
        return path;
      }, '');
      for (const dir of dirs) {
        out += await this.execRaw(`os.mkdir('${dir}')`);
      }
    }
    // write file
    const hexArray = Array.from(contentUint8).map((c) => c.toString(16).padStart(2, '0'));
    out += await this.execRaw(`f=open('${dest}','w')\nw=f.write`);
    for (let i = 0; i < hexArray.length; i += FILE_CHUNK_SIZE_BLE) {
      // const bytes = hexArray.slice(i, i + FILE_CHUNK_SIZE_BLE).map((h) => `0x${h}`);
      // out += await this.execRaw(`w(bytes([${bytes.join(',')}]))`);
      const bytes = hexArray.slice(i, i + FILE_CHUNK_SIZE_BLE).map((h) => `\\x${h}`);
      out += await this.execRaw(`w(b"${bytes.join('')}")`);
      progress(parseInt(((i + FILE_CHUNK_SIZE) / hexArray.length) * 100));
    }
    out += await this.execRaw(`f.close()`);
    out += await this.exitRawRepl();
    progress(100);
    return out;
  }
}
