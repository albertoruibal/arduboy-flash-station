const FLASH_SIZE = 32768;
const PAGE_SIZE = 128;
const BOOTLOADER_START = 0x7000;
const BOOTLOADER_PAGE = BOOTLOADER_START / PAGE_SIZE;
const GRANT_WAIT_MS = 800;
const OPEN_RETRY_MS = 3000;
const SERIAL_TIMEOUT_MS = 5000;
const UPLOAD_BAUD = 57600;
const TOUCH_BAUD = 1200;

const DEVICE_TYPES = [
  { vid: 0x2341, pid: 0x0036, bootloader: true, description: "Arduboy/Leonardo bootloader" },
  { vid: 0x2341, pid: 0x8036, bootloader: false, description: "Arduboy/Leonardo" },
  { vid: 0x2a03, pid: 0x0036, bootloader: true, description: "Arduboy/Leonardo bootloader" },
  { vid: 0x2a03, pid: 0x8036, bootloader: false, description: "Arduboy/Leonardo" },
  { vid: 0x2341, pid: 0x0037, bootloader: true, description: "Arduino Micro bootloader" },
  { vid: 0x2341, pid: 0x8037, bootloader: false, description: "Arduino Micro" },
  { vid: 0x2a03, pid: 0x0037, bootloader: true, description: "Arduino Micro bootloader" },
  { vid: 0x2a03, pid: 0x8037, bootloader: false, description: "Arduino Micro" },
  { vid: 0x2341, pid: 0x0237, bootloader: true, description: "Genuino Micro bootloader" },
  { vid: 0x2341, pid: 0x8237, bootloader: false, description: "Genuino Micro" },
  { vid: 0x1b4f, pid: 0x9205, bootloader: true, description: "SparkFun Pro Micro bootloader" },
  { vid: 0x1b4f, pid: 0x9206, bootloader: false, description: "SparkFun Pro Micro" },
  { vid: 0x239a, pid: 0x000e, bootloader: true, description: "Adafruit ItsyBitsy bootloader" },
  { vid: 0x239a, pid: 0x800e, bootloader: false, description: "Adafruit ItsyBitsy" }
];

const PORT_HINT =
  "Close the Arduino IDE or serial monitor. Re-select the port and make sure no " +
  "other program is using it.";
const BOOTLOADER_HINT =
  "Click Enter bootloader again to reset the board and reselect the bootloader. " +
  "If that still fails, double-tap the reset button and choose the Arduboy " +
  "bootloader entry. Check the USB cable and that the board is powered.";

export class FlashError extends Error {
  constructor(code, message, hint = null) {
    super(message);
    this.name = "FlashError";
    this.code = code;
    this.hint = hint;
  }
}

function hex4(value) {
  return "0x" + (value >>> 0).toString(16).toUpperCase().padStart(4, "0");
}

function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

function withTimeout(promise, ms, phase) {
  let timer;
  const timeout = new Promise((resolve, reject) => {
    timer = setTimeout(() => {
      reject(
        new FlashError(
          "BOOTLOADER_TIMEOUT",
          phase + ": timed out after " + (ms / 1000).toFixed(1) + "s",
          BOOTLOADER_HINT
        )
      );
    }, ms);
  });
  return Promise.race([promise, timeout]).finally(() => clearTimeout(timer));
}

function withSoftTimeout(promise, ms, fallback) {
  let timer;
  const timeout = new Promise((resolve) => {
    timer = setTimeout(() => resolve(fallback), ms);
  });
  return Promise.race([promise, timeout]).finally(() => clearTimeout(timer));
}

function withWriteTimeout(promise, ms, phase) {
  let timer;
  const timeout = new Promise((resolve, reject) => {
    timer = setTimeout(() => {
      reject(
        new FlashError(
          "PORT_BUSY",
          phase + ": write timed out after " + (ms / 1000).toFixed(1) + "s",
          PORT_HINT
        )
      );
    }, ms);
  });
  return Promise.race([promise, timeout]).finally(() => clearTimeout(timer));
}

function wrapSerialError(error, phase) {
  if (error instanceof FlashError) return error;
  const name = error && error.name;
  const message = error && error.message ? error.message : String(error);
  if (name === "NotFoundError") {
    return new FlashError(
      "NO_DEVICE",
      phase + ": device not found (" + message + ")",
      "Connect the Arduboy by USB, then click Upload and select its port."
    );
  }
  if (name === "SecurityError") {
    return new FlashError(
      "PORT_BUSY",
      phase + ": browser blocked the serial port (" + message + ")",
      "Re-select the port and make sure this page is trusted (HTTPS or localhost)."
    );
  }
  return new FlashError("PORT_BUSY", phase + ": " + message, PORT_HINT);
}

function decodeRecord(line, lineNumber) {
  if (!line.startsWith(":")) {
    throw new FlashError(
      "HEX_BAD",
      "line " + lineNumber + ": record does not start with ':'"
    );
  }
  const hex = line.slice(1);
  if (!hex || hex.length % 2 !== 0 || !/^[0-9a-fA-F]+$/.test(hex)) {
    throw new FlashError("HEX_BAD", "line " + lineNumber + ": invalid hexadecimal data");
  }
  const record = new Uint8Array(hex.length / 2);
  for (let index = 0; index < record.length; index += 1) {
    record[index] = parseInt(hex.slice(index * 2, index * 2 + 2), 16);
  }
  return record;
}

export function parseIhex(text) {
  const data = new Uint8Array(FLASH_SIZE).fill(0xff);
  const usedPages = new Set();
  let dataBytes = 0;
  let maxAddress = -1;
  let sawEof = false;

  const lines = String(text).split(/\r?\n/);
  for (let index = 0; index < lines.length; index += 1) {
    const line = lines[index].trim();
    if (!line) continue;
    const lineNumber = index + 1;
    const record = decodeRecord(line, lineNumber);
    if (record.length < 5 || record.length !== record[0] + 5) {
      throw new FlashError("HEX_BAD", "line " + lineNumber + ": invalid record length");
    }
    let sum = 0;
    for (const byte of record) sum += byte;
    if ((sum & 0xff) !== 0) {
      throw new FlashError("HEX_BAD", "line " + lineNumber + ": checksum mismatch");
    }

    const count = record[0];
    const address = (record[1] << 8) | record[2];
    const recordType = record[3];
    const payload = record.subarray(4, 4 + count);

    if (recordType === 0) {
      if (count === 0) continue;
      const end = address + count;
      if (end > FLASH_SIZE) {
        throw new FlashError(
          "HEX_TOO_BIG",
          "line " + lineNumber + ": data ends at " + hex4(end - 1) +
            ", past the " + FLASH_SIZE + "-byte flash"
        );
      }
      data.set(payload, address);
      dataBytes += count;
      maxAddress = Math.max(maxAddress, end - 1);
      const firstPage = Math.floor(address / PAGE_SIZE);
      const lastPage = Math.floor((end - 1) / PAGE_SIZE);
      for (let page = firstPage; page <= lastPage; page += 1) usedPages.add(page);
    } else if (recordType === 1) {
      sawEof = true;
      break;
    } else if (recordType === 2 || recordType === 4) {
      throw new FlashError(
        "HEX_BAD",
        "line " + lineNumber + ": extended-address records are not supported"
      );
    } else if (recordType === 3 || recordType === 5) {
      continue;
    } else {
      throw new FlashError(
        "HEX_BAD",
        "line " + lineNumber + ": unknown record type " + recordType
      );
    }
  }

  if (!sawEof) throw new FlashError("HEX_BAD", "missing end-of-file record");
  if (usedPages.size === 0) throw new FlashError("HEX_BAD", "no program data found");

  const bootloaderPages = [...usedPages].filter((page) => page >= BOOTLOADER_PAGE);
  if (bootloaderPages.length) {
    const first = Math.min(...bootloaderPages);
    throw new FlashError(
      "HEX_TOO_BIG",
      "image touches the Caterina bootloader at " + hex4(first * PAGE_SIZE) +
        "; maximum program address is " + hex4(BOOTLOADER_START - 1),
      "Rebuild the game without bootloader data or choose a build that fits in " +
        "28672 bytes."
    );
  }

  return {
    data,
    usedPages: [...usedPages].sort((a, b) => a - b),
    dataBytes,
    maxAddress
  };
}

export function browserSupport() {
  if (typeof navigator === "undefined" || !("serial" in navigator)) {
    return {
      supported: false,
      reason: "This browser does not expose the Web Serial API. Use desktop Chrome or Edge."
    };
  }
  if (!globalThis.isSecureContext) {
    return {
      supported: false,
      reason: "Web Serial requires HTTPS or localhost. Open the station over HTTPS."
    };
  }
  return { supported: true, reason: "" };
}

export function describePort(port) {
  let info = {};
  try {
    info = port.getInfo ? port.getInfo() : {};
  } catch (error) {
    info = {};
  }
  const vid = info.usbVendorId;
  const pid = info.usbProductId;
  const match = DEVICE_TYPES.find((type) => type.vid === vid && type.pid === pid);
  if (!match) return null;
  return {
    vid,
    pid,
    bootloader: match.bootloader,
    description: match.description
  };
}

function isBootloaderPort(port) {
  const info = describePort(port);
  return Boolean(info && info.bootloader);
}

function isSketchPort(port) {
  const info = describePort(port);
  return Boolean(info && !info.bootloader);
}

export function classifyPort(port) {
  const info = describePort(port);
  if (!info) return null;
  return info.bootloader ? "bootloader" : "sketch";
}

export function chooseInitialPort(ports = []) {
  return ports.find(isBootloaderPort) || ports.find(isSketchPort) || null;
}

export function nextFlashAction({ ports = [], touched = false } = {}) {
  const bootloader = ports.find(isBootloaderPort);
  if (bootloader) return { action: "use-bootloader", port: bootloader };
  if (touched) return { action: "request-bootloader" };
  const sketch = ports.find(isSketchPort);
  if (sketch) return { action: "use-sketch", port: sketch };
  return { action: "request-all" };
}

export function canRetryBootloaderFromClick(error) {
  return Boolean(error && (error.code === "NO_ACTIVATION" || error.code === "NO_DEVICE"));
}

function portFilters(bootloaderOnly) {
  return DEVICE_TYPES.filter((type) => !bootloaderOnly || type.bootloader).map((type) => ({
    usbVendorId: type.vid,
    usbProductId: type.pid
  }));
}

export async function probe() {
  const support = browserSupport();
  if (!support.supported) {
    return { supported: false, state: "UNAVAILABLE", reason: support.reason, devices: [] };
  }
  let ports = [];
  try {
    const listed = await withSoftTimeout(navigator.serial.getPorts(), 2000, null);
    if (listed === null) {
      return {
        supported: true,
        state: "NO_DEVICE",
        reason: "Timed out listing serial ports.",
        devices: []
      };
    }
    ports = listed;
  } catch (error) {
    return {
      supported: true,
      state: "NO_DEVICE",
      reason: "Could not list granted ports: " + error.message,
      devices: []
    };
  }
  const devices = ports
    .map((port) => {
      const info = describePort(port);
      return info ? { port, ...info } : null;
    })
    .filter(Boolean);
  const state = devices.some((device) => device.bootloader)
    ? "BOOTLOADER"
    : devices.length
      ? "READY"
      : "NO_DEVICE";
  return { supported: true, state, reason: "", devices };
}

export function watch(callback) {
  if (typeof navigator === "undefined" || !("serial" in navigator)) {
    return () => {};
  }
  const handler = () => callback();
  navigator.serial.addEventListener("connect", handler);
  navigator.serial.addEventListener("disconnect", handler);
  return () => {
    navigator.serial.removeEventListener("connect", handler);
    navigator.serial.removeEventListener("disconnect", handler);
  };
}

export async function requestPort(bootloaderOnly = false) {
  try {
    return await navigator.serial.requestPort({ filters: portFilters(bootloaderOnly) });
  } catch (error) {
    if (error && error.name === "NotFoundError") {
      throw new FlashError(
        "NO_DEVICE",
        "no serial port selected",
        "Click Upload and choose the Arduboy port in the browser prompt."
      );
    }
    if (error && error.name === "SecurityError") {
      throw new FlashError(
        "NO_ACTIVATION",
        "the browser blocked the serial picker without a fresh click",
        "Click Select bootloader & flash and choose the Arduboy bootloader."
      );
    }
    throw wrapSerialError(error, "select serial port");
  }
}

function retryableOpenError(error) {
  return Boolean(error && (error.name === "NotFoundError" || error.name === "NetworkError"));
}

async function openPortWithRetry(port, baud, phase) {
  const deadline = Date.now() + OPEN_RETRY_MS;
  let lastError = null;
  for (;;) {
    try {
      await port.open({
        baudRate: baud,
        dataBits: 8,
        stopBits: 1,
        parity: "none",
        flowControl: "none"
      });
      return;
    } catch (error) {
      lastError = error;
      if (!retryableOpenError(error) || Date.now() >= deadline) break;
      await sleep(200);
    }
  }
  throw wrapSerialError(lastError, phase);
}

async function touchPort(port, log) {
  const info = describePort(port);
  log("1200-baud touch on " + (info ? info.description : "device"));
  await openPortWithRetry(port, TOUCH_BAUD, "1200-baud touch");
  try {
    await withSoftTimeout(port.close(), 2000, null);
  } catch (error) {
    log("Port closed during reset; continuing");
  }
}

async function waitForGrantedBootloader(timeoutMs = GRANT_WAIT_MS, log = () => {}) {
  log("Waiting for a granted Caterina bootloader");
  const deadline = Date.now() + timeoutMs;
  for (;;) {
    let ports = [];
    try {
      ports = (await withSoftTimeout(navigator.serial.getPorts(), 1000, [])) || [];
    } catch (error) {
      ports = [];
    }
    const candidate = ports.find(isBootloaderPort);
    if (candidate) {
      log("Bootloader found");
      return candidate;
    }
    if (Date.now() >= deadline) return null;
    await sleep(120);
  }
}

function waitForPortDisconnect(port, timeoutMs) {
  if (typeof navigator === "undefined" || !navigator.serial ||
      typeof navigator.serial.addEventListener !== "function") {
    return Promise.resolve(false);
  }
  const info = describePort(port);
  return new Promise((resolve) => {
    let settled = false;
    const finish = (value) => {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      navigator.serial.removeEventListener("disconnect", handler);
      resolve(value);
    };
    const handler = (event) => {
      const target = event && event.target;
      if (target === port) return finish(true);
      const targetInfo = describePort(target);
      if (info && targetInfo && !info.bootloader && !targetInfo.bootloader &&
          targetInfo.vid === info.vid && targetInfo.pid === info.pid) {
        finish(true);
      }
    };
    const timer = setTimeout(() => finish(false), timeoutMs);
    navigator.serial.addEventListener("disconnect", handler);
  });
}

async function openBootloaderWithRetry(port) {
  return openPortWithRetry(port, UPLOAD_BAUD, "open bootloader port");
}

class ByteReader {
  constructor(reader) {
    this.reader = reader;
    this.buffer = new Uint8Array(0);
  }

  async readExact(size, phase, timeoutMs = SERIAL_TIMEOUT_MS) {
    const deadline = Date.now() + timeoutMs;
    while (this.buffer.length < size) {
      const remaining = deadline - Date.now();
      if (remaining <= 0) {
        throw new FlashError(
          "BOOTLOADER_TIMEOUT",
          phase + ": timed out after " + (timeoutMs / 1000).toFixed(1) + "s",
          BOOTLOADER_HINT
        );
      }
      let result;
      try {
        result = await withTimeout(this.reader.read(), remaining, phase);
      } catch (error) {
        throw wrapSerialError(error, phase);
      }
      if (result.done) {
        throw new FlashError(
          "BOOTLOADER_TIMEOUT",
          phase + ": serial port closed",
          BOOTLOADER_HINT
        );
      }
      if (result.value && result.value.length) {
        const merged = new Uint8Array(this.buffer.length + result.value.length);
        merged.set(this.buffer);
        merged.set(result.value, this.buffer.length);
        this.buffer = merged;
      }
    }
    const out = this.buffer.slice(0, size);
    this.buffer = this.buffer.slice(size);
    return out;
  }
}

async function writeBytes(writer, bytes, phase) {
  try {
    await withWriteTimeout(writer.write(bytes), SERIAL_TIMEOUT_MS, phase);
  } catch (error) {
    throw wrapSerialError(error, phase);
  }
}

async function selectPage(reader, writer, page) {
  await writeBytes(writer, new Uint8Array([0x41, page >> 2, (page & 3) << 6]), "select page " + page);
  await reader.readExact(1, "select page " + page);
}

async function flashPages(reader, writer, firmware, verify, log) {
  const total = firmware.usedPages.length;
  log("Flashing " + total * PAGE_SIZE + " bytes (" + total + " flash pages)");
  for (let index = 0; index < total; index += 1) {
    const page = firmware.usedPages[index];
    await selectPage(reader, writer, page);
    await writeBytes(writer, new Uint8Array([0x42, 0x00, 0x80, 0x46]), "write page " + page);
    await writeBytes(
      writer,
      firmware.data.subarray(page * PAGE_SIZE, (page + 1) * PAGE_SIZE),
      "write page " + page
    );
    await reader.readExact(1, "write page " + page);
    if ((index + 1) % 16 === 0 || index + 1 === total) {
      log("  wrote " + (index + 1) + "/" + total + " pages");
    }
  }

  if (!verify) return;

  log("Verifying " + total * PAGE_SIZE + " bytes (" + total + " flash pages)");
  for (let index = 0; index < total; index += 1) {
    const page = firmware.usedPages[index];
    await selectPage(reader, writer, page);
    await writeBytes(writer, new Uint8Array([0x67, 0x00, 0x80, 0x46]), "read page " + page);
    const received = await reader.readExact(PAGE_SIZE, "read page " + page);
    const expected = firmware.data.subarray(page * PAGE_SIZE, (page + 1) * PAGE_SIZE);
    for (let offset = 0; offset < PAGE_SIZE; offset += 1) {
      if (received[offset] !== expected[offset]) {
        throw new FlashError(
          "VERIFY_FAILED",
          "verify mismatch at " + hex4(page * PAGE_SIZE + offset),
          "Reconnect the device and retry. If it persists, check the USB cable and power."
        );
      }
    }
    if ((index + 1) % 16 === 0 || index + 1 === total) {
      log("  verified " + (index + 1) + "/" + total + " pages");
    }
  }
}

export async function flashFirmware({
  hexText = null,
  loadHex = null,
  port: selectedPort = null,
  requestBootloader = null,
  log = () => {},
  verify = true
}) {
  const support = browserSupport();
  if (!support.supported) {
    throw new FlashError(
      "NO_DEVICE",
      support.reason,
      "Use desktop Chrome/Edge over HTTPS or localhost."
    );
  }

  let port = selectedPort;
  if (!port) {
    let ports = [];
    try {
      ports = (await withSoftTimeout(navigator.serial.getPorts(), 1000, [])) || [];
    } catch (error) {
      ports = [];
    }
    const plan = nextFlashAction({ ports, touched: false });
    if (plan.action === "use-bootloader" || plan.action === "use-sketch") {
      port = plan.port;
    } else {
      port = await requestPort(false);
    }
  }

  let info = describePort(port);
  if (!info) {
    throw new FlashError(
      "NO_DEVICE",
      "the selected serial device is not a known Arduboy/Leonardo",
      "Choose the Arduboy port in the browser prompt."
    );
  }
  log("Selected " + info.description);

  const text = typeof loadHex === "function" ? await loadHex() : hexText;
  if (typeof text !== "string" || !text.trim()) {
    throw new FlashError("HEX_BAD", "no firmware hex provided");
  }
  const firmware = parseIhex(text);
  log(
    "Loaded " + firmware.dataBytes + " data bytes, " + firmware.usedPages.length +
      " pages, max address " + hex4(firmware.maxAddress)
  );

  if (!info.bootloader) {
    const touchStart = Date.now();
    const disconnected = waitForPortDisconnect(port, 2000);
    await touchPort(port, log);
    const resetSeen = await disconnected;
    const settleMs = resetSeen ? 900 : 1200;
    const elapsed = Date.now() - touchStart;
    if (elapsed < settleMs) {
      await sleep(settleMs - elapsed);
    }
    log(resetSeen
      ? "Board reset; opening the bootloader picker"
      : "Waiting before the bootloader picker");
    let boot = await waitForGrantedBootloader(800, log);
    if (!boot) {
      if (typeof requestBootloader !== "function") {
        throw new FlashError(
          "BOOTLOADER_SELECT",
          "the Caterina bootloader needs to be selected after the reset",
          BOOTLOADER_HINT
        );
      }
      boot = await requestBootloader({ immediate: true });
      if (!boot) {
        throw new FlashError(
          "BOOTLOADER_SELECT",
          "no bootloader was selected",
          "Click Select bootloader & flash and choose the Arduboy bootloader."
        );
      }
      const bootInfo = describePort(boot);
      if (!bootInfo || !bootInfo.bootloader) {
        throw new FlashError(
          "BOOTLOADER_SELECT",
          "the selected device is not a Caterina bootloader",
          "Choose the Arduboy bootloader entry in the browser prompt."
        );
      }
    }
    port = boot;
    info = describePort(port) || info;
    log("Bootloader found on " + info.description);
  } else {
    log("Device is already in the bootloader");
  }

  await openBootloaderWithRetry(port);
  let byteReader = null;
  let writer = null;
  try {
    if (!port.readable || !port.writable) {
      throw new FlashError("PORT_BUSY", "serial port is not readable/writable", PORT_HINT);
    }
    await sleep(100);
    byteReader = new ByteReader(port.readable.getReader());
    writer = port.writable.getWriter();

    log("Checking bootloader version (V)");
    await writeBytes(writer, new Uint8Array([0x56]), "version check");
    const version = await byteReader.readExact(2, "version check");
    log("Bootloader version: " + String.fromCharCode(...version));
    if (version[0] === 0x31 && version[1] === 0x30) {
      log("Checking lock bits (r)");
      await writeBytes(writer, new Uint8Array([0x72]), "lock-bit check");
      const lockBits = await byteReader.readExact(1, "lock-bit check");
      log("Lock bits: 0x" + lockBits[0].toString(16).toUpperCase().padStart(2, "0"));
    }

    await flashPages(byteReader, writer, firmware, verify, log);

    log("Exiting bootloader (E)");
    try {
      await writeBytes(writer, new Uint8Array([0x45]), "exit bootloader");
      await byteReader.readExact(1, "exit bootloader", 1000);
    } catch (error) {
      log("Bootloader exit acknowledged without data");
    }
  } finally {
    if (byteReader) {
      try {
        await byteReader.reader.cancel();
      } catch (error) {
        // ignore
      }
      try {
        byteReader.reader.releaseLock();
      } catch (error) {
        // ignore
      }
    }
    if (writer) {
      try {
        writer.releaseLock();
      } catch (error) {
        // ignore
      }
    }
    try {
      await port.close();
    } catch (error) {
      // ignore
    }
  }

  log("Upload success");
  return {
    pages: firmware.usedPages.length,
    bytesWritten: firmware.usedPages.length * PAGE_SIZE,
    verified: verify,
    description: info.description
  };
}

const api = {
  FlashError,
  parseIhex,
  browserSupport,
  describePort,
  classifyPort,
  chooseInitialPort,
  nextFlashAction,
  canRetryBootloaderFromClick,
  requestPort,
  probe,
  watch,
  flashFirmware
};

if (typeof window !== "undefined") {
  window.ArduboyFlash = api;
  window.dispatchEvent(new Event("arduboy-flash-ready"));
}
