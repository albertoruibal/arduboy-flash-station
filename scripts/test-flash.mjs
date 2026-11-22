import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

import {
  FlashError,
  describePort,
  parseIhex,
  classifyPort,
  chooseInitialPort,
  nextFlashAction,
  canRetryBootloaderFromClick,
  requestPort,
  flashFirmware
} from "../web/flash.js";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");

function ihexRecord(type, address, payload = []) {
  const bytes = [payload.length, (address >> 8) & 0xff, address & 0xff, type, ...payload];
  const sum = bytes.reduce((total, byte) => total + byte, 0);
  bytes.push((0x100 - (sum & 0xff)) & 0xff);
  return bytes.map((byte) => byte.toString(16).toUpperCase().padStart(2, "0")).join("");
}

function ihex(records) {
  return records.map((record) => ":" + record).join("\r\n") + "\r\n";
}

const EOF = ihexRecord(1, 0);

function expectCode(fn, code) {
  assert.throws(fn, (error) => {
    assert.ok(error instanceof FlashError, "expected FlashError");
    assert.equal(error.code, code);
    return true;
  });
}

test("parses data, marks pages, and fills flash with 0xFF", () => {
  const firmware = parseIhex(ihex([ihexRecord(0, 0, [0x01, 0x02, 0x03, 0x04]), EOF]));
  assert.equal(firmware.dataBytes, 4);
  assert.equal(firmware.maxAddress, 3);
  assert.deepEqual(firmware.usedPages, [0]);
  assert.equal(firmware.data.length, 32768);
  assert.deepEqual([...firmware.data.slice(0, 6)], [1, 2, 3, 4, 0xff, 0xff]);
});

test("marks every page a record spans", () => {
  const firmware = parseIhex(ihex([ihexRecord(0, 0x7f, [0xaa, 0xbb]), EOF]));
  assert.deepEqual(firmware.usedPages, [0, 1]);
  assert.equal(firmware.data[0x7f], 0xaa);
  assert.equal(firmware.data[0x80], 0xbb);
});

test("rejects a checksum mismatch", () => {
  const good = ihexRecord(0, 0, [0x10, 0x20]);
  const bad = good.slice(0, -2) + (good.slice(-2) === "00" ? "01" : "00");
  expectCode(() => parseIhex(ihex([bad, EOF])), "HEX_BAD");
});

test("rejects a missing EOF record", () => {
  expectCode(() => parseIhex(ihex([ihexRecord(0, 0, [0x00])])), "HEX_BAD");
});

test("rejects extended-address records", () => {
  expectCode(() => parseIhex(ihex([ihexRecord(4, 0, [0x00, 0x01]), EOF])), "HEX_BAD");
});

test("rejects unknown record types", () => {
  expectCode(() => parseIhex(ihex([ihexRecord(6, 0, []), EOF])), "HEX_BAD");
});

test("rejects data past the 32 KiB flash", () => {
  expectCode(() => parseIhex(ihex([ihexRecord(0, 0x8000, [0x00]), EOF])), "HEX_TOO_BIG");
});

test("rejects data touching the Caterina bootloader", () => {
  expectCode(() => parseIhex(ihex([ihexRecord(0, 0x7000, [0x00]), EOF])), "HEX_TOO_BIG");
});

test("rejects an empty image", () => {
  expectCode(() => parseIhex(ihex([EOF])), "HEX_BAD");
});

test("describePort recognises the sketch and bootloader PIDs", () => {
  const sketch = describePort({ getInfo: () => ({ usbVendorId: 0x2341, usbProductId: 0x8036 }) });
  assert.equal(sketch.bootloader, false);
  const bootloader = describePort({ getInfo: () => ({ usbVendorId: 0x2341, usbProductId: 0x0036 }) });
  assert.equal(bootloader.bootloader, true);
  assert.equal(describePort({ getInfo: () => ({ usbVendorId: 0x1234, usbProductId: 0x5678 }) }), null);
});

function mockPort(vid, pid) {
  return { getInfo: () => ({ usbVendorId: vid, usbProductId: pid }) };
}

const sketchPort = mockPort(0x2341, 0x8036);
const bootloaderPort = mockPort(0x2341, 0x0036);
const unknownPort = mockPort(0x1234, 0x5678);

test("classifyPort labels sketch, bootloader, and unknown ports", () => {
  assert.equal(classifyPort(sketchPort), "sketch");
  assert.equal(classifyPort(bootloaderPort), "bootloader");
  assert.equal(classifyPort(unknownPort), null);
});

test("chooseInitialPort prefers a granted bootloader", () => {
  assert.equal(chooseInitialPort([sketchPort, bootloaderPort]), bootloaderPort);
  assert.equal(chooseInitialPort([sketchPort]), sketchPort);
  assert.equal(chooseInitialPort([unknownPort]), null);
  assert.equal(chooseInitialPort([]), null);
});

test("nextFlashAction flashes a bootloader without touching a sketch", () => {
  const plan = nextFlashAction({ ports: [bootloaderPort] });
  assert.equal(plan.action, "use-bootloader");
  assert.equal(plan.port, bootloaderPort);
});

test("nextFlashAction touches a granted sketch before requesting the bootloader", () => {
  const plan = nextFlashAction({ ports: [sketchPort] });
  assert.equal(plan.action, "use-sketch");
  assert.equal(plan.port, sketchPort);
});

test("nextFlashAction asks for a port when nothing is granted", () => {
  assert.equal(nextFlashAction({ ports: [] }).action, "request-all");
  assert.equal(nextFlashAction({ ports: [unknownPort] }).action, "request-all");
});

test("nextFlashAction requests the bootloader after the touch", () => {
  assert.equal(nextFlashAction({ ports: [], touched: true }).action, "request-bootloader");
  assert.equal(
    nextFlashAction({ ports: [sketchPort], touched: true }).action,
    "request-bootloader"
  );
});

test("canRetryBootloaderFromClick only retries cancelled or blocked pickers", () => {
  assert.equal(canRetryBootloaderFromClick({ code: "NO_DEVICE" }), true);
  assert.equal(canRetryBootloaderFromClick({ code: "NO_ACTIVATION" }), true);
  assert.equal(canRetryBootloaderFromClick({ code: "PORT_BUSY" }), false);
  assert.equal(canRetryBootloaderFromClick(null), false);
});

test("requestPort distinguishes a blocked picker from a cancelled picker", async (t) => {
  const navigatorDescriptor = Object.getOwnPropertyDescriptor(globalThis, "navigator");
  const secureContext = globalThis.isSecureContext;
  const serial = { requestPort: async () => {} };
  Object.defineProperty(globalThis, "navigator", {
    value: { serial },
    configurable: true,
    writable: true
  });
  globalThis.isSecureContext = true;
  t.after(() => {
    if (navigatorDescriptor) {
      Object.defineProperty(globalThis, "navigator", navigatorDescriptor);
    } else {
      delete globalThis.navigator;
    }
    globalThis.isSecureContext = secureContext;
  });

  serial.requestPort = async () => {
    const error = new Error("needs a gesture");
    error.name = "SecurityError";
    throw error;
  };
  await assert.rejects(requestPort(true), (error) => {
    assert.ok(error instanceof FlashError);
    assert.equal(error.code, "NO_ACTIVATION");
    return true;
  });

  serial.requestPort = async () => {
    const error = new Error("cancelled");
    error.name = "NotFoundError";
    throw error;
  };
  await assert.rejects(requestPort(true), (error) => {
    assert.ok(error instanceof FlashError);
    assert.equal(error.code, "NO_DEVICE");
    return true;
  });
});

test("flashFirmware touches a sketch and then asks for the bootloader", async (t) => {
  const opened = [];
  const listeners = new Set();
  const sketch = {
    getInfo: () => ({ usbVendorId: 0x2341, usbProductId: 0x8036 }),
    open: async (options) => opened.push(options.baudRate),
    close: async () => {
      for (const handler of [...listeners]) handler({ target: sketch });
    }
  };
  const bootloader = {
    getInfo: () => ({ usbVendorId: 0x2341, usbProductId: 0x0036 }),
    open: async () => {
      const error = new Error("device lost during enumeration");
      error.name = "InvalidStateError";
      throw error;
    },
    close: async () => {}
  };
  const bootloaderRequests = [];

  const navigatorDescriptor = Object.getOwnPropertyDescriptor(globalThis, "navigator");
  const secureContext = globalThis.isSecureContext;
  Object.defineProperty(globalThis, "navigator", {
    value: {
      serial: {
        getPorts: async () => [],
        requestPort: async () => bootloader,
        addEventListener: (type, handler) => {
          if (type === "disconnect") listeners.add(handler);
        },
        removeEventListener: (type, handler) => {
          if (type === "disconnect") listeners.delete(handler);
        }
      }
    },
    configurable: true,
    writable: true
  });
  globalThis.isSecureContext = true;
  t.after(() => {
    if (navigatorDescriptor) {
      Object.defineProperty(globalThis, "navigator", navigatorDescriptor);
    } else {
      delete globalThis.navigator;
    }
    globalThis.isSecureContext = secureContext;
  });

  await assert.rejects(
    flashFirmware({
      hexText: ihex([ihexRecord(0, 0, [0x01, 0x02]), EOF]),
      port: sketch,
      requestBootloader: async (options) => {
        bootloaderRequests.push(options);
        return bootloader;
      },
      verify: false
    }),
    (error) => {
      assert.ok(error instanceof FlashError);
      assert.equal(error.code, "PORT_BUSY");
      return true;
    }
  );

  assert.deepEqual(opened, [1200]);
  assert.equal(bootloaderRequests.length, 1);
  assert.equal(bootloaderRequests[0].immediate, true);
});

test("parses a real cached PipeBoy build", (t) => {
  const builds = path.join(ROOT, "library", "pipeboy", "builds");
  if (!fs.existsSync(builds)) {
    t.skip("no PipeBoy builds cached");
    return;
  }
  const candidates = fs
    .readdirSync(builds, { withFileTypes: true })
    .filter((entry) => entry.isDirectory())
    .map((entry) => path.join(builds, entry.name, "game.hex"))
    .filter((file) => fs.existsSync(file));
  if (!candidates.length) {
    t.skip("no PipeBoy game.hex cached");
    return;
  }
  const firmware = parseIhex(fs.readFileSync(candidates[0], "ascii"));
  assert.ok(firmware.usedPages.length > 0);
  assert.ok(firmware.dataBytes > 0);
  assert.ok(firmware.maxAddress < 0x7000);
  assert.ok(firmware.usedPages.every((page) => page < 224));
});
