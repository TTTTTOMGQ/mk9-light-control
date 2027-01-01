// MK9 status-light HID helper for the DSH plugin (native Rust, no external crates).
//
// Build (see dsh-plugin/build-helper-rust.ps1):
//   rustc --edition=2021 -C opt-level=s -C lto=fat -C codegen-units=1 -C panic=abort -C strip=symbols
//         --remap-path-prefix=<repo>=. -o dsh-plugin/mk9_hid.exe dsh-plugin/mk9_hid.rs
//
// Status writes go to the Lenovo MK9 17EF:61B6 MI_01 col03 interface as
// HID Feature Report 0x05 = [0x05, 0x53, state, 0x00, 0x00, 0x00], state 0..6.
// Before a status is actually sent (including one-shot and shutdown writes),
// the helper reads the 42-byte lighting-mode report 0x0A from col06. If byte 1
// is not Game Mode 12 it copies the report, changes only byte 1 to 12, writes
// it back, waits 250 ms and requires a full 42-byte read-back match before
// sending 0x05. Already-12 reports are read but never rewritten. This 0x0A
// mode change persists in the keyboard. When no status needs to be sent, 0x0A
// is neither read nor written. No 0x0B/0x0C/0x09 or 0x75/ISP command is used.
//
// Daemon (used by the DSH plugin host bridge):
//   mk9_hid.exe --poll-ms 1000 --initial-state 3 [--mock]
//   stdin : {"type":"state","state":0..6} | {"type":"shutdown","state":0|null}
//           | {"type":"simulate","connected":bool,"failWrites":bool}  (mock only)
//   stdout: ready / device / sent / error / exit  (one JSON object per line)
// One-shot:
//   mk9_hid.exe --state N [--dry-run] [--json] [--mock]
// Mock mode (--mock or MK9_LIGHT_MOCK=1/true/yes/on) never loads hid.dll or
// setupapi.dll; fake writes append JSONL {"state":N,"report":"0553NN000000"}
// to MK9_MOCK_WRITES. Test-only mock flags: --mock-disconnected,
// --mock-fail-writes, --mock-fail-lookup, --mock-mode, --mock-mode-missing,
// --mock-mode-read-fail, --mock-mode-write-fail, --mock-mode-verify-fail.

use std::collections::VecDeque;
use std::ffi::c_void;
use std::fs::{self, OpenOptions};
use std::io::{self, BufRead, BufReader, Write};
use std::path::PathBuf;
use std::process;
use std::sync::{Arc, Condvar, Mutex, OnceLock};
use std::time::{Duration, Instant};

const REPORT_ID: u8 = 0x05;
const COMMAND_STATUS: u8 = 0x53;
const REPORT_LENGTH: usize = 6;
const MOCK_DEVICE_PATH: &str = r"\\?\hid#vid_17ef&pid_61b6&mi_01&col03#mk9-mock";
const MOCK_MODE_PATH: &str = r"\\?\hid#vid_17ef&pid_61b6&col06#mk9-mock";
const NO_DEVICE_MSG: &str = "MK9 application interface (17EF:61B6, mi_01&col03) not found; keyboard absent or in bootloader/ISP mode";
const MODE_REPORT_ID: u8 = 0x0A;
const MODE_REPORT_LENGTH: usize = 42;
const GAME_MODE: u8 = 12;
const MODE_VERIFY_DELAY_MS: u64 = 250;
const MODE_RETRY_DEFAULT_MS: f64 = 5000.0;

const EXIT_OK: i32 = 0;
const EXIT_ERROR: i32 = 1;
const EXIT_INVALID: i32 = 2;
const EXIT_DEVICE_NOT_FOUND: i32 = 3;
const EXIT_WRITE_FAILED: i32 = 4;
const EXIT_UNSUPPORTED: i32 = 5;

// ---- errors (type names kept so daemon messages match the C#/Python helpers) ----
#[derive(Clone, Debug)]
struct HidError {
    type_name: &'static str,
    message: String,
}

impl HidError {
    fn new(type_name: &'static str, message: impl Into<String>) -> Self {
        HidError { type_name, message: message.into() }
    }
    fn write(message: impl Into<String>) -> Self {
        HidError::new("HidWriteError", message)
    }
    fn enumeration(message: impl Into<String>) -> Self {
        HidError::new("HidEnumerationError", message)
    }
    #[allow(dead_code)]
    fn platform(message: impl Into<String>) -> Self {
        HidError::new("PlatformUnsupportedError", message)
    }
}

// ---- protocol helpers ----
fn is_valid_state(state: i64) -> bool {
    (0..=6).contains(&state)
}

fn build_report(state: i64) -> [u8; REPORT_LENGTH] {
    [REPORT_ID, COMMAND_STATUS, state as u8, 0, 0, 0]
}

// Defense in depth: refuse anything except 05 53 state 00 00 00 (state 0..6).
fn validate_report(report: &[u8]) -> Result<(), String> {
    if report.len() != REPORT_LENGTH
        || report[0] != REPORT_ID
        || report[1] != COMMAND_STATUS
        || report[2] > 6
        || report[3] != 0
        || report[4] != 0
        || report[5] != 0
    {
        return Err("refusing to write: report is not the allowed 0x05/0x53 status report".to_string());
    }
    Ok(())
}

// True only for hid# 17EF:61B6 interfaces whose path names MI_01 col03.
fn matches_device_path(path: &str) -> bool {
    let lower = path.to_lowercase();
    lower.contains("hid#") && lower.contains("vid_17ef&pid_61b6") && lower.contains("mi_01&col03#")
}

// True only for hid# 17EF:61B6 interfaces whose path names col06 (0x0A mode report).
fn matches_mode_path(path: &str) -> bool {
    let lower = path.to_lowercase();
    lower.contains("hid#") && lower.contains("vid_17ef&pid_61b6") && lower.contains("&col06#")
}

// Deterministic mock 0x0A report: [0A, mode, 01, 03, 04, 05, 06, ..., 29].
fn mock_mode_template(mode: u8) -> [u8; MODE_REPORT_LENGTH] {
    let mut buf = [0u8; MODE_REPORT_LENGTH];
    buf[0] = MODE_REPORT_ID;
    buf[1] = mode;
    buf[2] = 0x01;
    buf[3] = 0x03;
    buf[4] = 0x04;
    for i in 5..MODE_REPORT_LENGTH {
        buf[i] = i as u8;
    }
    buf
}

// Refuse anything except a 42-byte report starting with 0x0A.
fn validate_mode_report(report: &[u8]) -> Result<(), String> {
    if report.len() != MODE_REPORT_LENGTH || report[0] != MODE_REPORT_ID {
        return Err("refusing to write: report is not a 42-byte 0x0A mode report".to_string());
    }
    Ok(())
}

fn hex(data: &[u8]) -> String {
    let mut out = String::with_capacity(data.len() * 2);
    for b in data {
        out.push_str(&format!("{:02x}", b));
    }
    out
}

fn short(text: &str, limit: usize) -> String {
    if text.chars().count() <= limit {
        return text.to_string();
    }
    let mut out: String = text.chars().take(limit.saturating_sub(3)).collect();
    out.push_str("...");
    out
}

// ---- minimal JSON parser/writer (same output style as the C# helper) ----
mod json {
    #[derive(Clone, Debug)]
    pub enum JsonValue {
        Null,
        Bool(bool),
        Int(i64),
        Float(f64),
        Str(String),
        Array(Vec<JsonValue>),
        Object(Vec<(String, JsonValue)>),
    }

    impl JsonValue {
        pub fn get(&self, key: &str) -> Option<&JsonValue> {
            if let JsonValue::Object(pairs) = self {
                pairs.iter().rev().find(|(k, _)| k == key).map(|(_, v)| v)
            } else {
                None
            }
        }
    }

    struct Parser<'a> {
        s: &'a str,
        b: &'a [u8],
        pos: usize,
    }

    impl<'a> Parser<'a> {
        fn skip_ws(&mut self) {
            while self.pos < self.b.len()
                && matches!(self.b[self.pos], b' ' | b'\t' | b'\r' | b'\n')
            {
                self.pos += 1;
            }
        }

        fn parse_value(&mut self) -> Result<JsonValue, String> {
            self.skip_ws();
            if self.pos >= self.b.len() {
                return Err("unexpected end of JSON".to_string());
            }
            match self.b[self.pos] {
                b'{' => self.parse_object(),
                b'[' => self.parse_array(),
                b'"' => self.parse_string().map(JsonValue::Str),
                b't' => {
                    self.expect("true")?;
                    Ok(JsonValue::Bool(true))
                }
                b'f' => {
                    self.expect("false")?;
                    Ok(JsonValue::Bool(false))
                }
                b'n' => {
                    self.expect("null")?;
                    Ok(JsonValue::Null)
                }
                b'-' | b'0'..=b'9' => self.parse_number(),
                _ => Err("unexpected character".to_string()),
            }
        }

        fn expect(&mut self, literal: &str) -> Result<(), String> {
            if self.s[self.pos..].starts_with(literal) {
                self.pos += literal.len();
                Ok(())
            } else {
                Err("invalid literal".to_string())
            }
        }

        fn parse_object(&mut self) -> Result<JsonValue, String> {
            let mut pairs: Vec<(String, JsonValue)> = Vec::new();
            self.pos += 1; // '{'
            self.skip_ws();
            if self.pos < self.b.len() && self.b[self.pos] == b'}' {
                self.pos += 1;
                return Ok(JsonValue::Object(pairs));
            }
            loop {
                self.skip_ws();
                if self.pos >= self.b.len() || self.b[self.pos] != b'"' {
                    return Err("expected object key".to_string());
                }
                let key = self.parse_string()?;
                self.skip_ws();
                if self.pos >= self.b.len() || self.b[self.pos] != b':' {
                    return Err("expected ':'".to_string());
                }
                self.pos += 1;
                let value = self.parse_value()?;
                if let Some(slot) = pairs.iter_mut().find(|(k, _)| *k == key) {
                    slot.1 = value;
                } else {
                    pairs.push((key, value));
                }
                self.skip_ws();
                if self.pos >= self.b.len() {
                    return Err("unexpected end of object".to_string());
                }
                match self.b[self.pos] {
                    b',' => self.pos += 1,
                    b'}' => {
                        self.pos += 1;
                        return Ok(JsonValue::Object(pairs));
                    }
                    _ => return Err("expected ',' or '}'".to_string()),
                }
            }
        }

        fn parse_array(&mut self) -> Result<JsonValue, String> {
            let mut items: Vec<JsonValue> = Vec::new();
            self.pos += 1; // '['
            self.skip_ws();
            if self.pos < self.b.len() && self.b[self.pos] == b']' {
                self.pos += 1;
                return Ok(JsonValue::Array(items));
            }
            loop {
                items.push(self.parse_value()?);
                self.skip_ws();
                if self.pos >= self.b.len() {
                    return Err("unexpected end of array".to_string());
                }
                match self.b[self.pos] {
                    b',' => self.pos += 1,
                    b']' => {
                        self.pos += 1;
                        return Ok(JsonValue::Array(items));
                    }
                    _ => return Err("expected ',' or ']'".to_string()),
                }
            }
        }

        fn parse_string(&mut self) -> Result<String, String> {
            self.pos += 1; // opening quote
            let mut units: Vec<u16> = Vec::new();
            loop {
                if self.pos >= self.b.len() {
                    return Err("unterminated string".to_string());
                }
                let b = self.b[self.pos];
                if b == b'"' {
                    self.pos += 1;
                    return Ok(String::from_utf16_lossy(&units));
                }
                if b == b'\\' {
                    self.pos += 1;
                    if self.pos >= self.b.len() {
                        return Err("unterminated escape".to_string());
                    }
                    let e = self.b[self.pos];
                    self.pos += 1;
                    match e {
                        b'"' => units.push(b'"' as u16),
                        b'\\' => units.push(b'\\' as u16),
                        b'/' => units.push(b'/' as u16),
                        b'b' => units.push(8),
                        b'f' => units.push(12),
                        b'n' => units.push(10),
                        b'r' => units.push(13),
                        b't' => units.push(9),
                        b'u' => {
                            if self.pos + 4 > self.s.len() {
                                return Err("bad unicode escape".to_string());
                            }
                            let code = u16::from_str_radix(&self.s[self.pos..self.pos + 4], 16)
                                .map_err(|_| "bad unicode escape".to_string())?;
                            units.push(code);
                            self.pos += 4;
                        }
                        _ => return Err("bad escape".to_string()),
                    }
                } else if b < 0x20 {
                    return Err("control character in string".to_string());
                } else if b < 0x80 {
                    units.push(b as u16);
                    self.pos += 1;
                } else {
                    let ch = self.s[self.pos..].chars().next().ok_or_else(|| "bad utf8".to_string())?;
                    let mut buf = [0u16; 2];
                    for unit in ch.encode_utf16(&mut buf) {
                        units.push(*unit);
                    }
                    self.pos += ch.len_utf8();
                }
            }
        }

        fn parse_number(&mut self) -> Result<JsonValue, String> {
            let start = self.pos;
            if self.b[self.pos] == b'-' {
                self.pos += 1;
            }
            if self.pos >= self.b.len() {
                return Err("bad number".to_string());
            }
            if self.b[self.pos] == b'0' {
                self.pos += 1;
            } else if (b'1'..=b'9').contains(&self.b[self.pos]) {
                while self.pos < self.b.len() && self.b[self.pos].is_ascii_digit() {
                    self.pos += 1;
                }
            } else {
                return Err("bad number".to_string());
            }
            let mut is_float = false;
            if self.pos < self.b.len() && self.b[self.pos] == b'.' {
                is_float = true;
                self.pos += 1;
                if self.pos >= self.b.len() || !self.b[self.pos].is_ascii_digit() {
                    return Err("bad number".to_string());
                }
                while self.pos < self.b.len() && self.b[self.pos].is_ascii_digit() {
                    self.pos += 1;
                }
            }
            if self.pos < self.b.len() && (self.b[self.pos] == b'e' || self.b[self.pos] == b'E') {
                is_float = true;
                self.pos += 1;
                if self.pos < self.b.len() && (self.b[self.pos] == b'+' || self.b[self.pos] == b'-') {
                    self.pos += 1;
                }
                if self.pos >= self.b.len() || !self.b[self.pos].is_ascii_digit() {
                    return Err("bad number".to_string());
                }
                while self.pos < self.b.len() && self.b[self.pos].is_ascii_digit() {
                    self.pos += 1;
                }
            }
            let token = &self.s[start..self.pos];
            if !is_float {
                if let Ok(n) = token.parse::<i64>() {
                    return Ok(JsonValue::Int(n));
                }
            }
            token
                .parse::<f64>()
                .map(JsonValue::Float)
                .map_err(|_| "bad number".to_string())
        }
    }

    pub fn parse(text: &str) -> Result<JsonValue, String> {
        let mut parser = Parser { s: text, b: text.as_bytes(), pos: 0 };
        let value = parser.parse_value()?;
        parser.skip_ws();
        if parser.pos != parser.b.len() {
            return Err("extra data after JSON value".to_string());
        }
        Ok(value)
    }

    // ASCII-only JSON string (non-ASCII escaped as \uXXXX, like the C# helper).
    pub fn quote(s: &str) -> String {
        let mut out = String::with_capacity(s.len() + 2);
        out.push('"');
        for unit in s.encode_utf16() {
            match unit {
                0x22 => out.push_str("\\\""),
                0x5C => out.push_str("\\\\"),
                0x08 => out.push_str("\\b"),
                0x0C => out.push_str("\\f"),
                0x0A => out.push_str("\\n"),
                0x0D => out.push_str("\\r"),
                0x09 => out.push_str("\\t"),
                u if u < 0x20 || u > 0x7E => out.push_str(&format!("\\u{:04x}", u)),
                u => out.push(char::from_u32(u as u32).unwrap_or('?')),
            }
        }
        out.push('"');
        out
    }

    pub fn write(value: &JsonValue) -> String {
        match value {
            JsonValue::Null => "null".to_string(),
            JsonValue::Bool(b) => (if *b { "true" } else { "false" }).to_string(),
            JsonValue::Int(n) => n.to_string(),
            JsonValue::Float(f) => {
                if f.is_finite() {
                    format!("{}", f)
                } else {
                    "null".to_string()
                }
            }
            JsonValue::Str(s) => quote(s),
            JsonValue::Array(items) => {
                let parts: Vec<String> = items.iter().map(write).collect();
                format!("[{}]", parts.join(","))
            }
            JsonValue::Object(pairs) => {
                let parts: Vec<String> = pairs
                    .iter()
                    .map(|(k, v)| format!("{}:{}", quote(k), write(v)))
                    .collect();
                format!("{{{}}}", parts.join(","))
            }
        }
    }
}

// ---- backends ----
struct MockHidBackend {
    connected: bool,
    fail_writes: bool,
    fail_lookup: bool,
    writes_path: Option<PathBuf>,
    writes: Vec<(i64, String)>,
    lookup_calls: u64,
    write_calls: u64,
    mode_report: [u8; MODE_REPORT_LENGTH],
    mode_present: bool,
    mode_read_fail: bool,
    mode_write_fail: bool,
    mode_verify_fail: bool,
    mode_writes_path: Option<PathBuf>,
}

impl MockHidBackend {
    fn new() -> Self {
        MockHidBackend {
            connected: true,
            fail_writes: false,
            fail_lookup: false,
            writes_path: None,
            writes: Vec::new(),
            lookup_calls: 0,
            write_calls: 0,
            mode_report: mock_mode_template(GAME_MODE),
            mode_present: true,
            mode_read_fail: false,
            mode_write_fail: false,
            mode_verify_fail: false,
            mode_writes_path: None,
        }
    }

    fn find_devices(&mut self) -> Result<(Option<String>, Option<String>), HidError> {
        self.lookup_calls += 1;
        if self.fail_lookup {
            return Err(HidError::enumeration("simulated enumeration failure (mock)"));
        }
        if !self.connected {
            return Ok((None, None));
        }
        let state = Some(MOCK_DEVICE_PATH.to_string());
        let mode = if self.mode_present { Some(MOCK_MODE_PATH.to_string()) } else { None };
        Ok((state, mode))
    }

    fn read_mode_report(&mut self, path: &str) -> Result<[u8; MODE_REPORT_LENGTH], HidError> {
        if !matches_mode_path(path) {
            return Err(HidError::new("HidReadError", "refusing to open a device path that is not 17EF:61B6 col06"));
        }
        if !self.connected || !self.mode_present {
            return Err(HidError::new("HidReadError", "MK9 col06 device not connected (mock)"));
        }
        if self.mode_read_fail {
            return Err(HidError::new("HidReadError", "simulated mode read failure (mock)"));
        }
        Ok(self.mode_report)
    }

    fn write_mode_report(&mut self, path: &str, report: &[u8; MODE_REPORT_LENGTH]) -> Result<(), HidError> {
        validate_mode_report(report).map_err(|m| HidError::new("ArgumentException", m))?;
        if !matches_mode_path(path) {
            return Err(HidError::new("HidWriteError", "refusing to open a device path that is not 17EF:61B6 col06"));
        }
        if !self.connected || !self.mode_present {
            return Err(HidError::new("HidWriteError", "MK9 col06 device not connected (mock)"));
        }
        if self.mode_write_fail {
            return Err(HidError::new("HidWriteError", "simulated mode write failure (mock)"));
        }
        let mode = report[1];
        let report_hex = hex(report);
        if let Some(writes_path) = &self.mode_writes_path {
            let result = (|| -> io::Result<()> {
                if let Some(parent) = writes_path.parent() {
                    if !parent.as_os_str().is_empty() {
                        fs::create_dir_all(parent)?;
                    }
                }
                let mut file = OpenOptions::new().create(true).append(true).open(writes_path)?;
                writeln!(file, "{{\"mode\":{},\"report\":\"{}\"}}", mode, report_hex)?;
                Ok(())
            })();
            if let Err(exc) = result {
                return Err(HidError::new("HidWriteError", format!("mock mode log failed: {}", exc)));
            }
        }
        if !self.mode_verify_fail {
            self.mode_report = *report;
        }
        Ok(())
    }

    fn write_feature(&mut self, path: &str, report: &[u8]) -> Result<(), HidError> {
        validate_report(report).map_err(|m| HidError::new("ArgumentException", m))?;
        if !self.connected || !matches_device_path(path) {
            return Err(HidError::write("MK9 col03 device not connected (mock)"));
        }
        self.write_calls += 1;
        if self.fail_writes {
            return Err(HidError::write("simulated write failure (mock)"));
        }
        let state = report[2] as i64;
        let report_hex = hex(report);
        if let Some(writes_path) = &self.writes_path {
            let result = (|| -> io::Result<()> {
                if let Some(parent) = writes_path.parent() {
                    if !parent.as_os_str().is_empty() {
                        fs::create_dir_all(parent)?;
                    }
                }
                let mut file = OpenOptions::new().create(true).append(true).open(writes_path)?;
                writeln!(file, "{{\"state\":{},\"report\":\"{}\"}}", state, report_hex)?;
                Ok(())
            })();
            if let Err(exc) = result {
                return Err(HidError::write(format!("mock write log failed: {}", exc)));
            }
        }
        self.writes.push((state, report_hex));
        Ok(())
    }
}

#[cfg(windows)]
mod win {
    use super::*;

    #[repr(C)]
    #[derive(Clone, Copy)]
    pub struct Guid {
        pub data1: u32,
        pub data2: u16,
        pub data3: u16,
        pub data4: [u8; 8],
    }
    impl Guid {
        pub fn zero() -> Self {
            Guid { data1: 0, data2: 0, data3: 0, data4: [0; 8] }
        }
    }

    #[repr(C)]
    pub struct SpDeviceInterfaceData {
        pub cb_size: u32,
        pub interface_class_guid: Guid,
        pub flags: u32,
        pub reserved: *mut c_void,
    }

    type FnSetupDiGetClassDevsW =
        unsafe extern "system" fn(*const Guid, *const u16, *mut c_void, u32) -> *mut c_void;
    type FnSetupDiEnumDeviceInterfaces = unsafe extern "system" fn(
        *mut c_void,
        *mut c_void,
        *const Guid,
        u32,
        *mut SpDeviceInterfaceData,
    ) -> i32;
    type FnSetupDiGetDeviceInterfaceDetailW = unsafe extern "system" fn(
        *mut c_void,
        *mut SpDeviceInterfaceData,
        *mut c_void,
        u32,
        *mut u32,
        *mut c_void,
    ) -> i32;
    type FnSetupDiDestroyDeviceInfoList = unsafe extern "system" fn(*mut c_void) -> i32;
    type FnHidDGetHidGuid = unsafe extern "system" fn(*mut Guid);
    type FnHidDSetFeature = unsafe extern "system" fn(*mut c_void, *mut c_void, u32) -> u8;
    type FnHidDGetFeature = unsafe extern "system" fn(*mut c_void, *mut c_void, u32) -> u8;

    extern "system" {
        fn LoadLibraryExW(name: *const u16, file: *mut c_void, flags: u32) -> *mut c_void;
        fn GetProcAddress(module: *mut c_void, name: *const u8) -> *mut c_void;
        fn GetLastError() -> u32;
        fn CreateFileW(
            file_name: *const u16,
            desired_access: u32,
            share_mode: u32,
            security_attributes: *mut c_void,
            creation_disposition: u32,
            flags_and_attributes: u32,
            template_file: *mut c_void,
        ) -> *mut c_void;
        fn CloseHandle(handle: *mut c_void) -> i32;
    }

    const GENERIC_READ: u32 = 0x80000000;
    const GENERIC_WRITE: u32 = 0x40000000;
    const FILE_SHARE_READ: u32 = 1;
    const FILE_SHARE_WRITE: u32 = 2;
    const OPEN_EXISTING: u32 = 3;
    const DIGCF_PRESENT: u32 = 0x02;
    const DIGCF_DEVICEINTERFACE: u32 = 0x10;
    const ERROR_NO_MORE_ITEMS: u32 = 259;
    const INVALID_HANDLE: *mut c_void = usize::MAX as *mut c_void;
    const LOAD_LIBRARY_SEARCH_SYSTEM32: u32 = 0x00000800;

    fn wide(s: &str) -> Vec<u16> {
        s.encode_utf16().chain(std::iter::once(0)).collect()
    }

    pub struct RealApi {
        _setupapi: *mut c_void,
        _hid: *mut c_void,
        devs: FnSetupDiGetClassDevsW,
        enum_ifaces: FnSetupDiEnumDeviceInterfaces,
        detail: FnSetupDiGetDeviceInterfaceDetailW,
        destroy: FnSetupDiDestroyDeviceInfoList,
        set_feature: FnHidDSetFeature,
        get_feature: FnHidDGetFeature,
        guid: Guid,
    }

    unsafe fn proc_addr(module: *mut c_void, name: &str) -> Result<*mut c_void, HidError> {
        let mut bytes = name.as_bytes().to_vec();
        bytes.push(0);
        let addr = GetProcAddress(module, bytes.as_ptr());
        if addr.is_null() {
            return Err(HidError::new("HidError", format!("GetProcAddress {} failed", name)));
        }
        Ok(addr)
    }

    // setupapi.dll and hid.dll are loaded lazily from System32 only (never in
    // mock mode), so a mock daemon does not load them at all and the plugin
    // directory cannot shadow either DLL.
    unsafe fn load_api() -> Result<RealApi, HidError> {
        let setup_name = wide("setupapi.dll");
        let setupapi = LoadLibraryExW(
            setup_name.as_ptr(),
            std::ptr::null_mut(),
            LOAD_LIBRARY_SEARCH_SYSTEM32,
        );
        if setupapi.is_null() {
            return Err(HidError::new(
                "HidError",
                format!("LoadLibraryExW setupapi.dll failed (Win32 error {})", GetLastError()),
            ));
        }
        let hid_name = wide("hid.dll");
        let hid = LoadLibraryExW(
            hid_name.as_ptr(),
            std::ptr::null_mut(),
            LOAD_LIBRARY_SEARCH_SYSTEM32,
        );
        if hid.is_null() {
            return Err(HidError::new(
                "HidError",
                format!("LoadLibraryExW hid.dll failed (Win32 error {})", GetLastError()),
            ));
        }
        let devs: FnSetupDiGetClassDevsW = std::mem::transmute(proc_addr(setupapi, "SetupDiGetClassDevsW")?);
        let enum_ifaces: FnSetupDiEnumDeviceInterfaces =
            std::mem::transmute(proc_addr(setupapi, "SetupDiEnumDeviceInterfaces")?);
        let detail: FnSetupDiGetDeviceInterfaceDetailW =
            std::mem::transmute(proc_addr(setupapi, "SetupDiGetDeviceInterfaceDetailW")?);
        let destroy: FnSetupDiDestroyDeviceInfoList =
            std::mem::transmute(proc_addr(setupapi, "SetupDiDestroyDeviceInfoList")?);
        let get_guid: FnHidDGetHidGuid = std::mem::transmute(proc_addr(hid, "HidD_GetHidGuid")?);
        let set_feature: FnHidDSetFeature = std::mem::transmute(proc_addr(hid, "HidD_SetFeature")?);
        let get_feature: FnHidDGetFeature = std::mem::transmute(proc_addr(hid, "HidD_GetFeature")?);
        let mut guid = Guid::zero();
        get_guid(&mut guid);
        Ok(RealApi {
            _setupapi: setupapi,
            _hid: hid,
            devs,
            enum_ifaces,
            detail,
            destroy,
            set_feature,
            get_feature,
            guid,
        })
    }

    fn utf16_path_from_detail(buf: &[u8]) -> String {
        let mut units: Vec<u16> = Vec::new();
        let mut i = 4usize;
        while i + 2 <= buf.len() {
            let unit = u16::from_le_bytes([buf[i], buf[i + 1]]);
            if unit == 0 {
                break;
            }
            units.push(unit);
            i += 2;
        }
        String::from_utf16_lossy(&units)
    }

    pub struct WinHidBackend {
        api: Option<RealApi>,
    }

    impl WinHidBackend {
        pub fn new() -> Self {
            WinHidBackend { api: None }
        }

        fn api(&mut self) -> Result<&RealApi, HidError> {
            if self.api.is_none() {
                self.api = Some(unsafe { load_api()? });
            }
            Ok(self.api.as_ref().expect("api initialized"))
        }

        pub fn find_devices(&mut self) -> Result<(Option<String>, Option<String>), HidError> {
            let api = self.api()?;
            unsafe {
                let hdev = (api.devs)(
                    &api.guid,
                    std::ptr::null(),
                    std::ptr::null_mut(),
                    DIGCF_PRESENT | DIGCF_DEVICEINTERFACE,
                );
                if hdev.is_null() || hdev == INVALID_HANDLE {
                    return Err(HidError::enumeration(format!(
                        "SetupDiGetClassDevsW failed (Win32 error {})",
                        GetLastError()
                    )));
                }
                let result = (|| -> Result<(Option<String>, Option<String>), HidError> {
                    let mut state_path: Option<String> = None;
                    let mut mode_path: Option<String> = None;
                    let mut iface = SpDeviceInterfaceData {
                        cb_size: std::mem::size_of::<SpDeviceInterfaceData>() as u32,
                        interface_class_guid: Guid::zero(),
                        flags: 0,
                        reserved: std::ptr::null_mut(),
                    };
                    let mut index: u32 = 0;
                    loop {
                        iface.cb_size = std::mem::size_of::<SpDeviceInterfaceData>() as u32;
                        if (api.enum_ifaces)(hdev, std::ptr::null_mut(), &api.guid, index, &mut iface) == 0 {
                            let err = GetLastError();
                            if err == ERROR_NO_MORE_ITEMS {
                                return Ok((state_path, mode_path));
                            }
                            return Err(HidError::enumeration(format!(
                                "SetupDiEnumDeviceInterfaces failed (Win32 error {})",
                                err
                            )));
                        }
                        index += 1;
                        let mut required: u32 = 0;
                        (api.detail)(
                            hdev,
                            &mut iface,
                            std::ptr::null_mut(),
                            0,
                            &mut required,
                            std::ptr::null_mut(),
                        );
                        if required == 0 {
                            continue;
                        }
                        let mut buf: Vec<u8> = vec![0u8; required as usize];
                        // cbSize is 8 on 64-bit, 6 on 32-bit; path WCHAR starts at offset 4.
                        let cb: u32 = if std::mem::size_of::<usize>() == 8 { 8 } else { 6 };
                        std::ptr::write_unaligned(buf.as_mut_ptr() as *mut u32, cb);
                        if (api.detail)(
                            hdev,
                            &mut iface,
                            buf.as_mut_ptr() as *mut c_void,
                            required,
                            &mut required,
                            std::ptr::null_mut(),
                        ) == 0
                        {
                            continue;
                        }
                        let path = utf16_path_from_detail(&buf);
                        if state_path.is_none() && matches_device_path(&path) {
                            state_path = Some(path.clone());
                        }
                        if mode_path.is_none() && matches_mode_path(&path) {
                            mode_path = Some(path);
                        }
                        if state_path.is_some() && mode_path.is_some() {
                            return Ok((state_path, mode_path));
                        }
                    }
                })();
                (api.destroy)(hdev);
                result
            }
        }

        pub fn write_feature(&mut self, path: &str, report: &[u8]) -> Result<(), HidError> {
            validate_report(report).map_err(|m| HidError::new("ArgumentException", m))?;
            if !matches_device_path(path) {
                return Err(HidError::write(
                    "refusing to open a device path that is not 17EF:61B6 MI_01 col03",
                ));
            }
            let api = self.api()?;
            unsafe {
                let wide_path = wide(path);
                let handle = CreateFileW(
                    wide_path.as_ptr(),
                    GENERIC_READ | GENERIC_WRITE,
                    FILE_SHARE_READ | FILE_SHARE_WRITE,
                    std::ptr::null_mut(),
                    OPEN_EXISTING,
                    0,
                    std::ptr::null_mut(),
                );
                if handle.is_null() || handle == INVALID_HANDLE {
                    return Err(HidError::write(format!(
                        "CreateFileW failed for MK9 col03 interface (Win32 error {})",
                        GetLastError()
                    )));
                }
                let mut buf = report.to_vec();
                let ok = (api.set_feature)(handle, buf.as_mut_ptr() as *mut c_void, buf.len() as u32);
                let err = GetLastError();
                CloseHandle(handle);
                if ok == 0 {
                    return Err(HidError::write(format!(
                        "HidD_SetFeature(report 0x05, 6 bytes) failed (Win32 error {})",
                        err
                    )));
                }
                Ok(())
            }
        }

        // Read the 42-byte 0x0A LED/mode report from the col06 interface (R|W access).
        pub fn read_mode_report(&mut self, path: &str) -> Result<[u8; MODE_REPORT_LENGTH], HidError> {
            if !matches_mode_path(path) {
                return Err(HidError::new(
                    "HidReadError",
                    "refusing to open a device path that is not 17EF:61B6 col06",
                ));
            }
            let api = self.api()?;
            unsafe {
                let wide_path = wide(path);
                let handle = CreateFileW(
                    wide_path.as_ptr(),
                    GENERIC_READ | GENERIC_WRITE,
                    FILE_SHARE_READ | FILE_SHARE_WRITE,
                    std::ptr::null_mut(),
                    OPEN_EXISTING,
                    0,
                    std::ptr::null_mut(),
                );
                if handle.is_null() || handle == INVALID_HANDLE {
                    return Err(HidError::new(
                        "HidReadError",
                        format!(
                            "CreateFileW failed for MK9 col06 interface (Win32 error {})",
                            GetLastError()
                        ),
                    ));
                }
                let mut buf = [0u8; MODE_REPORT_LENGTH];
                buf[0] = MODE_REPORT_ID;
                let ok = (api.get_feature)(
                    handle,
                    buf.as_mut_ptr() as *mut c_void,
                    MODE_REPORT_LENGTH as u32,
                );
                let err = GetLastError();
                CloseHandle(handle);
                if ok == 0 {
                    return Err(HidError::new(
                        "HidReadError",
                        format!(
                            "HidD_GetFeature(report 0x0A, 42 bytes) failed (Win32 error {})",
                            err
                        ),
                    ));
                }
                if buf[0] != MODE_REPORT_ID {
                    return Err(HidError::new(
                        "HidReadError",
                        format!(
                            "mode report shape invalid: first byte 0x{:02X}, expected 0x0A",
                            buf[0]
                        ),
                    ));
                }
                Ok(buf)
            }
        }

        // Write a complete 42-byte 0x0A report to the col06 interface (R|W access).
        pub fn write_mode_report(
            &mut self,
            path: &str,
            report: &[u8; MODE_REPORT_LENGTH],
        ) -> Result<(), HidError> {
            validate_mode_report(report).map_err(|m| HidError::new("ArgumentException", m))?;
            if !matches_mode_path(path) {
                return Err(HidError::new(
                    "HidWriteError",
                    "refusing to open a device path that is not 17EF:61B6 col06",
                ));
            }
            let api = self.api()?;
            unsafe {
                let wide_path = wide(path);
                let handle = CreateFileW(
                    wide_path.as_ptr(),
                    GENERIC_READ | GENERIC_WRITE,
                    FILE_SHARE_READ | FILE_SHARE_WRITE,
                    std::ptr::null_mut(),
                    OPEN_EXISTING,
                    0,
                    std::ptr::null_mut(),
                );
                if handle.is_null() || handle == INVALID_HANDLE {
                    return Err(HidError::new(
                        "HidWriteError",
                        format!(
                            "CreateFileW failed for MK9 col06 interface (Win32 error {})",
                            GetLastError()
                        ),
                    ));
                }
                let mut buf = report.to_vec();
                let ok = (api.set_feature)(
                    handle,
                    buf.as_mut_ptr() as *mut c_void,
                    MODE_REPORT_LENGTH as u32,
                );
                let err = GetLastError();
                CloseHandle(handle);
                if ok == 0 {
                    return Err(HidError::new(
                        "HidWriteError",
                        format!(
                            "HidD_SetFeature(report 0x0A, 42 bytes) failed (Win32 error {})",
                            err
                        ),
                    ));
                }
                Ok(())
            }
        }
    }
}

#[cfg(not(windows))]
mod win {
    use super::*;
    pub struct WinHidBackend;
    impl WinHidBackend {
        pub fn new() -> Self {
            WinHidBackend
        }
        pub fn find_devices(&mut self) -> Result<(Option<String>, Option<String>), HidError> {
            Err(HidError::platform(
                "real MK9 HID access needs Windows (hid.dll/setupapi.dll/kernel32.dll); inject a mock backend or use dry_run / --mock on other platforms",
            ))
        }
        pub fn write_feature(&mut self, _path: &str, _report: &[u8]) -> Result<(), HidError> {
            Err(HidError::platform(
                "real MK9 HID access needs Windows (hid.dll/setupapi.dll/kernel32.dll); inject a mock backend or use dry_run / --mock on other platforms",
            ))
        }
        pub fn read_mode_report(&mut self, _path: &str) -> Result<[u8; MODE_REPORT_LENGTH], HidError> {
            Err(HidError::platform(
                "real MK9 HID access needs Windows (hid.dll/setupapi.dll/kernel32.dll); inject a mock backend or use dry_run / --mock on other platforms",
            ))
        }
        pub fn write_mode_report(
            &mut self,
            _path: &str,
            _report: &[u8; MODE_REPORT_LENGTH],
        ) -> Result<(), HidError> {
            Err(HidError::platform(
                "real MK9 HID access needs Windows (hid.dll/setupapi.dll/kernel32.dll); inject a mock backend or use dry_run / --mock on other platforms",
            ))
        }
    }
}

use win::WinHidBackend;

enum Backend {
    Mock(MockHidBackend),
    Win(WinHidBackend),
}

impl Backend {
    fn find_devices(&mut self) -> Result<(Option<String>, Option<String>), HidError> {
        match self {
            Backend::Mock(b) => b.find_devices(),
            Backend::Win(b) => b.find_devices(),
        }
    }
    fn write_feature(&mut self, path: &str, report: &[u8]) -> Result<(), HidError> {
        match self {
            Backend::Mock(b) => b.write_feature(path, report),
            Backend::Win(b) => b.write_feature(path, report),
        }
    }
    fn read_mode_report(&mut self, path: &str) -> Result<[u8; MODE_REPORT_LENGTH], HidError> {
        match self {
            Backend::Mock(b) => b.read_mode_report(path),
            Backend::Win(b) => b.read_mode_report(path),
        }
    }
    fn write_mode_report(&mut self, path: &str, report: &[u8; MODE_REPORT_LENGTH]) -> Result<(), HidError> {
        match self {
            Backend::Mock(b) => b.write_mode_report(path, report),
            Backend::Win(b) => b.write_mode_report(path, report),
        }
    }
    fn is_mock(&self) -> bool {
        matches!(self, Backend::Mock(_))
    }
    fn mock_mut(&mut self) -> Option<&mut MockHidBackend> {
        match self {
            Backend::Mock(b) => Some(b),
            Backend::Win(_) => None,
        }
    }
}

// ---- environment switches (CLI / daemon only) ----
fn env_mock_enabled() -> bool {
    match std::env::var("MK9_LIGHT_MOCK") {
        Ok(v) => matches!(v.trim().to_lowercase().as_str(), "1" | "true" | "yes" | "on"),
        Err(_) => false,
    }
}

fn env_mock_writes_path() -> Option<PathBuf> {
    match std::env::var_os("MK9_MOCK_WRITES") {
        Some(v) => {
            let s = v.to_string_lossy();
            let trimmed = s.trim();
            if trimmed.is_empty() {
                None
            } else {
                Some(PathBuf::from(trimmed))
            }
        }
        None => None,
    }
}

fn env_mode_log_path() -> Option<PathBuf> {
    match std::env::var_os("MK9_MOCK_MODE_LOG") {
        Some(v) => {
            let s = v.to_string_lossy();
            let trimmed = s.trim();
            if trimmed.is_empty() {
                None
            } else {
                Some(PathBuf::from(trimmed))
            }
        }
        None => None,
    }
}

fn env_mode_retry_ms() -> f64 {
    match std::env::var("MK9_MODE_RETRY_MS") {
        Ok(v) => v
            .trim()
            .parse::<f64>()
            .ok()
            .filter(|x| *x > 0.0)
            .unwrap_or(MODE_RETRY_DEFAULT_MS),
        Err(_) => MODE_RETRY_DEFAULT_MS,
    }
}

// Best-effort Game Mode 12 check for the one-shot CLI. The daemon has its own
// latched/backoff version (ensure_mode12); failures here never change the
// one-shot result schema.
fn ensure_mode12_basic(backend: &mut Backend, mode_path: &str) -> Result<bool, HidError> {
    if !matches_mode_path(mode_path) {
        return Err(HidError::new("ModeError", "col06 path mismatch"));
    }
    let original = backend.read_mode_report(mode_path)?;
    if original[1] == GAME_MODE {
        return Ok(false);
    }
    let mut planned = original;
    planned[1] = GAME_MODE;
    backend.write_mode_report(mode_path, &planned)?;
    std::thread::sleep(Duration::from_millis(MODE_VERIFY_DELAY_MS));
    let readback = backend.read_mode_report(mode_path)?;
    if readback == planned {
        return Ok(true);
    }
    let _ = backend.write_mode_report(mode_path, &original);
    Err(HidError::new(
        "ModeVerifyError",
        format!(
            "mode verify failed after writing 12: read-back mode={} (expected 12)",
            readback[1]
        ),
    ))
}

// ---- one-shot ----
struct SendResult {
    ok: bool,
    state: i64,
    dry_run: bool,
    device_found: Option<bool>,
    path: Option<String>,
    report: Option<String>,
    sent_bytes: i64,
    error: Option<String>,
    error_code: Option<String>,
    mock: bool,
}

impl SendResult {
    fn to_json(&self) -> String {
        let mut sb = String::new();
        sb.push_str("{\"ok\":");
        sb.push_str(if self.ok { "true" } else { "false" });
        sb.push_str(",\"state\":");
        sb.push_str(&self.state.to_string());
        sb.push_str(",\"dry_run\":");
        sb.push_str(if self.dry_run { "true" } else { "false" });
        sb.push_str(",\"device_found\":");
        sb.push_str(match self.device_found {
            Some(true) => "true",
            Some(false) => "false",
            None => "null",
        });
        sb.push_str(",\"path\":");
        sb.push_str(&opt_json(&self.path));
        sb.push_str(",\"report\":");
        sb.push_str(&opt_json(&self.report));
        sb.push_str(",\"sent_bytes\":");
        sb.push_str(&self.sent_bytes.to_string());
        sb.push_str(",\"error\":");
        sb.push_str(&opt_json(&self.error));
        sb.push_str(",\"error_code\":");
        sb.push_str(&opt_json(&self.error_code));
        sb.push_str(",\"mock\":");
        sb.push_str(if self.mock { "true" } else { "false" });
        sb.push('}');
        sb
    }
}

fn opt_json(value: &Option<String>) -> String {
    match value {
        Some(v) => json::quote(v),
        None => "null".to_string(),
    }
}

fn send_state(state: i64, dry_run: bool, mut backend: Option<Backend>) -> SendResult {
    let mut r = SendResult {
        ok: false,
        state,
        dry_run,
        device_found: None,
        path: None,
        report: None,
        sent_bytes: 0,
        error: None,
        error_code: None,
        mock: backend.as_ref().map_or(false, |b| b.is_mock()),
    };
    if !is_valid_state(state) {
        r.error_code = Some("invalid-state".to_string());
        r.error = Some(format!("state must be an integer in 0..6, got {}", state));
        return r;
    }
    let report = build_report(state);
    r.report = Some(hex(&report));
    if dry_run {
        // Deliberately never touch the backend (no enumeration, no write).
        r.ok = true;
        return r;
    }
    let mut owned: Option<Backend>;
    let active: &mut Backend = match backend.as_mut() {
        Some(b) => b,
        None => {
            owned = Some(Backend::Win(WinHidBackend::new()));
            owned.as_mut().expect("owned backend")
        }
    };
    r.mock = active.is_mock();
    let (state_path, mode_path) = match active.find_devices() {
        Ok(pair) => pair,
        Err(exc) if exc.type_name == "PlatformUnsupportedError" => {
            r.error_code = Some("unsupported-platform".to_string());
            r.error = Some(exc.message);
            return r;
        }
        Err(exc) => {
            r.error_code = Some("enumerate-failed".to_string());
            r.error = Some(format!("device lookup failed: {}: {}", exc.type_name, exc.message));
            return r;
        }
    };
    let path = match state_path {
        Some(p) => p,
        None => {
            r.device_found = Some(false);
            r.error_code = Some("device-not-found".to_string());
            r.error = Some(NO_DEVICE_MSG.to_string());
            return r;
        }
    };
    r.device_found = Some(true);
    r.path = Some(path.clone());
    if !matches_device_path(&path) {
        r.error_code = Some("unexpected-device".to_string());
        r.error = Some("backend returned a path that is not 17EF:61B6 mi_01&col03; refusing to write".to_string());
        return r;
    }
    // Best-effort: make sure the keyboard is in Game Mode 12 before 0x53.
    if let Some(mode_path) = mode_path.as_deref() {
        let _ = ensure_mode12_basic(active, mode_path);
    }
    match active.write_feature(&path, &report) {
        Ok(()) => {}
        Err(exc) if exc.type_name == "PlatformUnsupportedError" => {
            r.error_code = Some("unsupported-platform".to_string());
            r.error = Some(exc.message);
            return r;
        }
        Err(exc) => {
            r.error_code = Some("write-failed".to_string());
            r.error = Some(format!("{}: {}", exc.type_name, exc.message));
            return r;
        }
    }
    r.ok = true;
    r.sent_bytes = REPORT_LENGTH as i64;
    r
}

fn exit_code_for(r: &SendResult) -> i32 {
    if r.ok {
        return EXIT_OK;
    }
    match r.error_code.as_deref() {
        Some("invalid-state") => EXIT_INVALID,
        Some("device-not-found") | Some("unexpected-device") => EXIT_DEVICE_NOT_FOUND,
        Some("write-failed") => EXIT_WRITE_FAILED,
        Some("unsupported-platform") => EXIT_UNSUPPORTED,
        _ => EXIT_ERROR,
    }
}

// ---- daemon ----
enum InboxItem {
    Line(String),
    Eof,
    Signal,
}

struct Inbox {
    queue: Mutex<VecDeque<InboxItem>>,
    cond: Condvar,
}

impl Inbox {
    fn new() -> Self {
        Inbox { queue: Mutex::new(VecDeque::new()), cond: Condvar::new() }
    }
    fn push(&self, item: InboxItem) {
        let mut q = self.queue.lock().unwrap_or_else(|e| e.into_inner());
        q.push_back(item);
        self.cond.notify_all();
    }
    fn take_timeout(&self, timeout: Duration) -> Option<InboxItem> {
        let mut q = self.queue.lock().unwrap_or_else(|e| e.into_inner());
        if q.is_empty() {
            if timeout.is_zero() {
                return None;
            }
            let (guard, _) = match self.cond.wait_timeout(q, timeout) {
                Ok(pair) => pair,
                Err(poisoned) => poisoned.into_inner(),
            };
            q = guard;
            if q.is_empty() {
                return None;
            }
        }
        q.pop_front()
    }
    fn try_take(&self) -> Option<InboxItem> {
        self.queue.lock().unwrap_or_else(|e| e.into_inner()).pop_front()
    }
}

static SIGNAL_INBOX: OnceLock<Arc<Inbox>> = OnceLock::new();

#[cfg(windows)]
unsafe extern "system" fn ctrl_handler(ctrl_type: u32) -> i32 {
    if ctrl_type == 0 || ctrl_type == 1 {
        if let Some(inbox) = SIGNAL_INBOX.get() {
            inbox.push(InboxItem::Signal);
            return 1;
        }
    }
    0
}

#[cfg(windows)]
extern "system" {
    fn SetConsoleCtrlHandler(
        handler: Option<unsafe extern "system" fn(u32) -> i32>,
        add: i32,
    ) -> i32;
}

struct Daemon {
    backend: Backend,
    mock: bool,
    poll_ms: u64,
    target_state: i64,
    connected: Option<bool>,
    path: Option<String>,
    last_success_state: Option<i64>,
    error_key: Option<String>,
    want_report_missing: bool,
    stop_requested: bool,
    stop_reason: Option<String>,
    start: Instant,
    mode_error_latch: Option<String>,
    mode_retry_at_ms: f64,
    mode_retry_ms: f64,
    mode_restore_attempted: bool,
}

impl Daemon {
    fn new(backend: Backend, initial: i64, poll_ms: i64, mock: bool) -> Self {
        Daemon {
            backend,
            mock,
            poll_ms: (poll_ms.max(20)) as u64,
            target_state: initial,
            connected: None,
            path: None,
            last_success_state: None,
            error_key: None,
            want_report_missing: true,
            stop_requested: false,
            stop_reason: None,
            start: Instant::now(),
            mode_error_latch: None,
            mode_retry_at_ms: 0.0,
            mode_retry_ms: env_mode_retry_ms(),
            mode_restore_attempted: false,
        }
    }

    fn now_ms(&self) -> f64 {
        self.start.elapsed().as_secs_f64() * 1000.0
    }

    fn emit(&mut self, line: &str) {
        let stdout = io::stdout();
        let mut lock = stdout.lock();
        let _ = lock.write_all(line.as_bytes());
        let _ = lock.write_all(b"\n");
        let _ = lock.flush();
    }

    fn emit_error(&mut self, code: &str, message: &str, state: Option<&json::JsonValue>) {
        let mut line = String::from("{\"event\":\"error\",\"code\":");
        line.push_str(&json::quote(code));
        line.push_str(",\"message\":");
        line.push_str(&json::quote(&short(message, 400)));
        if let Some(st) = state {
            line.push_str(",\"state\":");
            line.push_str(&json::write(st));
        }
        line.push('}');
        self.emit(&line);
    }

    // Latch device/write failures: one error event per (code, state) streak.
    fn fail(&mut self, code: &str, message: &str, state: i64) {
        let key = format!("{}:{}", code, state);
        if self.error_key.as_deref() == Some(key.as_str()) {
            return;
        }
        self.error_key = Some(key);
        self.emit_error(code, message, Some(&json::JsonValue::Int(state)));
    }

    fn error(&mut self, code: &str, message: &str) {
        self.emit_error(code, message, None);
    }

    fn error_state(&mut self, code: &str, message: &str, state: &json::JsonValue) {
        self.emit_error(code, message, Some(state));
    }

    fn finish(&mut self, reason: &str) {
        self.stop_requested = true;
        self.stop_reason = Some(reason.to_string());
    }

    fn transition(&mut self, new_path: Option<String>) {
        match &new_path {
            None => {
                if self.connected == Some(false) {
                    return;
                }
                self.connected = Some(false);
                self.path = None;
                self.emit("{\"event\":\"device\",\"connected\":false}");
            }
            Some(p) => {
                if self.connected == Some(true) && self.path.as_deref() == Some(p.as_str()) {
                    return;
                }
                self.connected = Some(true);
                self.path = Some(p.clone());
                let line = format!("{{\"event\":\"device\",\"connected\":true,\"path\":{}}}", json::quote(p));
                self.emit(&line);
            }
        }
        self.last_success_state = None;
        self.error_key = None;
        self.mode_error_latch = None;
        self.mode_retry_at_ms = 0.0;
        self.mode_restore_attempted = false;
    }

    fn mode_ok(&mut self) {
        self.mode_error_latch = None;
        self.mode_retry_at_ms = 0.0;
        self.mode_restore_attempted = false;
    }

    // Latch mode failures per code and cool down before the next attempt so a
    // persistent failure never writes 0x0A flash on every poll.
    fn mode_fail(&mut self, code: &str, message: &str, now_ms: f64) {
        self.mode_retry_at_ms = now_ms + self.mode_retry_ms;
        if self.mode_error_latch.as_deref() == Some(code) {
            return;
        }
        self.mode_error_latch = Some(code.to_string());
        self.error(code, message);
    }

    // Read the current 0x0A mode every poll while connected. If it is not 12,
    // keep the other 41 bytes, write byte1=12, wait 250 ms and read back.
    // Returns true when the mode was switched to 12 by this call.
    fn ensure_mode12(&mut self, mode_path: Option<&str>, now_ms: f64) -> bool {
        if now_ms < self.mode_retry_at_ms {
            return false;
        }
        let path = match mode_path {
            Some(p) if matches_mode_path(p) => p,
            _ => {
                self.mode_fail(
                    "mode-device-not-found",
                    "MK9 col06 mode interface not found; cannot verify Game Mode 12",
                    now_ms,
                );
                return false;
            }
        };
        let original = match self.backend.read_mode_report(path) {
            Ok(report) => report,
            Err(exc) => {
                let message = format!("mode read failed: {}", exc.message);
                self.mode_fail("mode-read-failed", &message, now_ms);
                return false;
            }
        };
        if original[1] == GAME_MODE {
            self.mode_ok();
            return false;
        }
        let mut planned = original;
        planned[1] = GAME_MODE;
        if let Err(exc) = self.backend.write_mode_report(path, &planned) {
            let message = format!("mode write failed: {}", exc.message);
            self.mode_fail("mode-write-failed", &message, now_ms);
            return false;
        }
        std::thread::sleep(Duration::from_millis(MODE_VERIFY_DELAY_MS));
        let readback = match self.backend.read_mode_report(path) {
            Ok(report) => report,
            Err(exc) => {
                let message = format!(
                    "mode verify failed after writing 12: read-back failed: {}",
                    exc.message
                );
                self.mode_fail("mode-verify-failed", &message, now_ms);
                return false;
            }
        };
        if readback == planned {
            self.mode_ok();
            return true;
        }
        // Mismatch: try once per failure streak to restore the original report.
        let mut restore_note = String::from("restore already attempted");
        if !self.mode_restore_attempted {
            self.mode_restore_attempted = true;
            restore_note = match self.backend.write_mode_report(path, &original) {
                Ok(()) => "restored original report".to_string(),
                Err(exc) => format!("restore failed: {}", exc.message),
            };
        }
        let message = format!(
            "mode verify failed after writing 12: read-back mode={} (expected 12); {}",
            readback[1], restore_note
        );
        self.mode_fail("mode-verify-failed", &message, now_ms);
        false
    }

    fn reconcile(&mut self) {
        let (state_found, mode_found) = match self.backend.find_devices() {
            Ok(pair) => pair,
            Err(exc) if exc.type_name == "PlatformUnsupportedError" => {
                self.transition(None);
                self.fail("unsupported-platform", &exc.message, self.target_state);
                return;
            }
            Err(exc) => {
                self.transition(None);
                let message = format!("device lookup failed: {}: {}", exc.type_name, exc.message);
                self.fail("enumerate-failed", &message, self.target_state);
                return;
            }
        };
        let found = match state_found {
            Some(p) if matches_device_path(&p) => Some(p),
            _ => None,
        };
        self.transition(found);
        let state = self.target_state;
        let found = match self.path.clone() {
            Some(p) => p,
            None => {
                if self.want_report_missing && self.last_success_state != Some(state) {
                    self.fail("device-not-found", NO_DEVICE_MSG, state);
                    self.want_report_missing = false;
                }
                return;
            }
        };
        if self.last_success_state == Some(state) {
            // Nothing to send: do not read or switch the 0x0A mode on this poll.
            self.want_report_missing = false;
            return;
        }
        // A 0x53 status write is about to happen: make sure Game Mode 12 first.
        let now_ms = self.now_ms();
        self.ensure_mode12(mode_found.as_deref(), now_ms);
        let report = build_report(state);
        match self.backend.write_feature(&found, &report) {
            Ok(()) => {}
            Err(exc) if exc.type_name == "PlatformUnsupportedError" => {
                self.last_success_state = None;
                self.fail("unsupported-platform", &exc.message, state);
                return;
            }
            Err(exc) => {
                self.last_success_state = None;
                let message = format!("{}: {}", exc.type_name, exc.message);
                self.fail("write-failed", &message, state);
                return;
            }
        }
        self.last_success_state = Some(state);
        self.error_key = None;
        self.want_report_missing = false;
        let line = format!(
            "{{\"event\":\"sent\",\"state\":{},\"report\":\"{}\",\"path\":{}}}",
            state,
            hex(&report),
            json::quote(&found)
        );
        self.emit(&line);
    }

    fn handle_line(&mut self, line: &str) {
        let text = line.trim();
        if text.is_empty() {
            return;
        }
        let parsed = match json::parse(text) {
            Ok(v) => v,
            Err(exc) => {
                let message = format!("stdin line is not valid JSON: {}", short(&exc, 120));
                self.error("invalid-message", &message);
                return;
            }
        };
        if !matches!(parsed, json::JsonValue::Object(_)) {
            self.error("invalid-message", "stdin message must be a JSON object");
            return;
        }
        let kind = parsed.get("type").cloned().unwrap_or(json::JsonValue::Null);
        match &kind {
            json::JsonValue::Str(s) if s == "state" => self.handle_state(&parsed),
            json::JsonValue::Str(s) if s == "shutdown" => self.handle_shutdown(&parsed),
            json::JsonValue::Str(s) if s == "simulate" => self.handle_simulate(&parsed),
            _ => {
                let message = format!("unknown message type: {}", repr(&kind));
                self.error("invalid-message", &message);
            }
        }
    }

    fn handle_state(&mut self, msg: &json::JsonValue) {
        let state_val = msg.get("state").cloned().unwrap_or(json::JsonValue::Null);
        let valid = match &state_val {
            json::JsonValue::Int(n) if is_valid_state(*n) => Some(*n),
            _ => None,
        };
        let state = match valid {
            Some(s) => s,
            None => {
                self.error_state("invalid-state", "state must be an integer in 0..6", &state_val);
                return;
            }
        };
        if state != self.target_state {
            self.target_state = state;
            self.want_report_missing = true;
            if self.error_key.as_deref().map_or(false, |k| k.starts_with("device-not-found:")) {
                self.error_key = None;
            }
        } else if self.last_success_state != Some(state)
            && (self.error_key.is_none()
                || self.error_key.as_deref().map_or(false, |k| k.starts_with("device-not-found:")))
        {
            // Same target repeated while the previous send never succeeded.
            self.want_report_missing = true;
        }
        self.reconcile();
    }

    fn handle_shutdown(&mut self, msg: &json::JsonValue) {
        let raw = msg.get("state").cloned().unwrap_or(json::JsonValue::Null);
        if matches!(raw, json::JsonValue::Null) {
            self.finish("shutdown");
            return;
        }
        if !matches!(&raw, json::JsonValue::Int(0)) {
            self.error_state(
                "invalid-state",
                "shutdown.state must be 0 or null; keyboard left unchanged",
                &raw,
            );
            self.finish("shutdown");
            return;
        }
        // state == 0: try exactly one write of 0 (even if 0 was already sent).
        match self.backend.find_devices() {
            Err(exc) => {
                let code = if exc.type_name == "PlatformUnsupportedError" {
                    "unsupported-platform"
                } else {
                    "enumerate-failed"
                };
                let message = format!("shutdown state 0 not written: {}", exc.message);
                self.error_state(code, &message, &json::JsonValue::Int(0));
            }
            Ok((Some(found), mode_path)) if matches_device_path(&found) => {
                // This is a 0x53 write too: ensure Game Mode 12 first (best effort).
                let now_ms = self.now_ms();
                self.ensure_mode12(mode_path.as_deref(), now_ms);
                let report = build_report(0);
                match self.backend.write_feature(&found, &report) {
                    Ok(()) => {
                        let line = format!(
                            "{{\"event\":\"sent\",\"state\":0,\"report\":\"{}\",\"path\":{}}}",
                            hex(&report),
                            json::quote(&found)
                        );
                        self.emit(&line);
                    }
                    Err(exc) => {
                        let code = if exc.type_name == "PlatformUnsupportedError" {
                            "unsupported-platform"
                        } else {
                            "write-failed"
                        };
                        let message = format!("shutdown state 0 write failed: {}", exc.message);
                        self.error_state(code, &message, &json::JsonValue::Int(0));
                    }
                }
            }
            Ok(_) => {
                self.error_state(
                    "device-not-found",
                    "shutdown state 0 not written: MK9 col03 interface not found",
                    &json::JsonValue::Int(0),
                );
            }
        }
        self.finish("shutdown");
    }

    fn handle_simulate(&mut self, msg: &json::JsonValue) {
        if !self.mock || self.backend.mock_mut().is_none() {
            self.error("unsupported-message", "simulate is only available in mock mode");
            return;
        }
        let mut changed = false;
        if let Some(value) = msg.get("connected") {
            match value {
                json::JsonValue::Bool(b) => {
                    if let Some(m) = self.backend.mock_mut() {
                        m.connected = *b;
                    }
                    changed = true;
                }
                _ => {
                    self.error("invalid-message", "simulate.connected must be a boolean");
                    return;
                }
            }
        }
        if let Some(value) = msg.get("failWrites") {
            match value {
                json::JsonValue::Bool(b) => {
                    if let Some(m) = self.backend.mock_mut() {
                        m.fail_writes = *b;
                    }
                    changed = true;
                }
                _ => {
                    self.error("invalid-message", "simulate.failWrites must be a boolean");
                    return;
                }
            }
        }
        for (key, field) in [
            ("modePresent", 0u8),
            ("modeReadFail", 1u8),
            ("modeWriteFail", 2u8),
            ("modeVerifyFail", 3u8),
        ] {
            if let Some(value) = msg.get(key) {
                match value {
                    json::JsonValue::Bool(b) => {
                        if let Some(m) = self.backend.mock_mut() {
                            match field {
                                0 => m.mode_present = *b,
                                1 => m.mode_read_fail = *b,
                                2 => m.mode_write_fail = *b,
                                _ => m.mode_verify_fail = *b,
                            }
                        }
                        changed = true;
                    }
                    _ => {
                        let message = format!("simulate.{} must be a boolean", key);
                        self.error("invalid-message", &message);
                        return;
                    }
                }
            }
        }
        if let Some(value) = msg.get("mode") {
            match value {
                json::JsonValue::Int(n) if (0..=255).contains(n) => {
                    if let Some(m) = self.backend.mock_mut() {
                        m.mode_report[1] = *n as u8;
                    }
                    changed = true;
                }
                _ => {
                    self.error("invalid-message", "simulate.mode must be an integer in 0..255");
                    return;
                }
            }
        }
        if !changed {
            self.error("invalid-message", "simulate needs connected and/or failWrites");
            return;
        }
        self.reconcile();
    }

    fn run(&mut self, inbox: &Arc<Inbox>) -> i32 {
        let ready = format!(
            "{{\"event\":\"ready\",\"mock\":{},\"poll_ms\":{},\"initial_state\":{},\"pid\":{}}}",
            if self.mock { "true" } else { "false" },
            self.poll_ms,
            self.target_state,
            process::id()
        );
        self.emit(&ready);
        let mut deadline = 0.0f64; // first reconcile happens immediately after "ready"
        while !self.stop_requested {
            let now_ms = self.now_ms();
            if now_ms >= deadline {
                self.reconcile();
                deadline = self.now_ms() + self.poll_ms as f64;
                if self.stop_requested {
                    break;
                }
            }
            let wait_ms = (deadline - self.now_ms()).max(0.0).ceil() as u64;
            let mut item = match inbox.take_timeout(Duration::from_millis(wait_ms)) {
                Some(i) => i,
                None => continue,
            };
            loop {
                match item {
                    InboxItem::Eof => {
                        if self.stop_reason.is_none() {
                            self.stop_reason = Some("stdin-eof".to_string());
                        }
                        self.stop_requested = true;
                        break;
                    }
                    InboxItem::Signal => {
                        if self.stop_reason.is_none() {
                            self.stop_reason = Some("signal".to_string());
                        }
                        self.stop_requested = true;
                        break;
                    }
                    InboxItem::Line(line) => {
                        self.handle_line(&line);
                        if self.stop_requested {
                            break;
                        }
                        match inbox.try_take() {
                            Some(next) => item = next,
                            None => break,
                        }
                    }
                }
            }
        }
        let reason = self.stop_reason.clone().unwrap_or_else(|| "shutdown".to_string());
        let line = format!("{{\"event\":\"exit\",\"reason\":{}}}", json::quote(&reason));
        self.emit(&line);
        EXIT_OK
    }
}

fn repr(value: &json::JsonValue) -> String {
    match value {
        json::JsonValue::Null => "None".to_string(),
        json::JsonValue::Str(s) => format!("'{}'", s),
        json::JsonValue::Bool(b) => (if *b { "True" } else { "False" }).to_string(),
        json::JsonValue::Int(n) => n.to_string(),
        json::JsonValue::Float(f) => format!("{}", f),
        other => json::write(other),
    }
}

// ---- CLI ----
fn usage() -> &'static str {
    "usage: mk9_hid.exe [--state N] [--dry-run] [--json] [--mock]\n                   [--mock-disconnected] [--mock-fail-writes] [--mock-fail-lookup]\n                   [--mock-mode N] [--mock-mode-missing] [--mock-mode-read-fail]\n                   [--mock-mode-write-fail] [--mock-mode-verify-fail]\n                   [--initial-state N] [--poll-ms N] [--serve]\nSend MK9 status-light state 0..6 via HID Feature Report 0x05 [05 53 state 00 00 00] on 17EF:61B6 MI_01 col03.\nBefore each 0x53 write the helper ensures the 0x0A LED mode is 12 (Game Mode) via col06."
}

struct Options {
    state: Option<i64>,
    initial_state: Option<i64>,
    poll_ms: Option<i64>,
    dry_run: bool,
    json: bool,
    mock: bool,
    mock_disconnected: bool,
    mock_fail_writes: bool,
    mock_fail_lookup: bool,
    mock_mode: Option<i64>,
    mock_mode_missing: bool,
    mock_mode_read_fail: bool,
    mock_mode_write_fail: bool,
    mock_mode_verify_fail: bool,
    serve: bool,
    show_help: bool,
    error: Option<String>,
}

impl Options {
    fn parse(args: &[String]) -> Self {
        let mut o = Options {
            state: None,
            initial_state: None,
            poll_ms: None,
            dry_run: false,
            json: false,
            mock: false,
            mock_disconnected: false,
            mock_fail_writes: false,
            mock_fail_lookup: false,
            mock_mode: None,
            mock_mode_missing: false,
            mock_mode_read_fail: false,
            mock_mode_write_fail: false,
            mock_mode_verify_fail: false,
            serve: false,
            show_help: false,
            error: None,
        };
        let mut i = 0usize;
        while i < args.len() {
            let arg = &args[i];
            let mut name = arg.as_str();
            let mut value: Option<String> = None;
            if arg.starts_with("--") {
                if let Some(eq) = arg.find('=') {
                    name = &arg[..eq];
                    value = Some(arg[eq + 1..].to_string());
                }
            }
            match name {
                "-h" | "--help" => o.show_help = true,
                "--dry-run" | "--json" | "--mock" | "--mock-disconnected"
                | "--mock-fail-writes" | "--mock-fail-lookup" | "--mock-mode-missing"
                | "--mock-mode-read-fail" | "--mock-mode-write-fail"
                | "--mock-mode-verify-fail" | "--serve" => {
                    if let Some(v) = value {
                        o.error = Some(format!("argument {}: ignored explicit argument '{}'", name, v));
                        return o;
                    }
                    match name {
                        "--dry-run" => o.dry_run = true,
                        "--json" => o.json = true,
                        "--mock" => o.mock = true,
                        "--mock-disconnected" => o.mock_disconnected = true,
                        "--mock-fail-writes" => o.mock_fail_writes = true,
                        "--mock-fail-lookup" => o.mock_fail_lookup = true,
                        "--mock-mode-missing" => o.mock_mode_missing = true,
                        "--mock-mode-read-fail" => o.mock_mode_read_fail = true,
                        "--mock-mode-write-fail" => o.mock_mode_write_fail = true,
                        "--mock-mode-verify-fail" => o.mock_mode_verify_fail = true,
                        _ => o.serve = true,
                    }
                }
                "--state" | "--initial-state" | "--poll-ms" | "--mock-mode" => {
                    let raw = match value {
                        Some(v) => v,
                        None => {
                            if i + 1 >= args.len() {
                                o.error = Some(format!("argument {}: expected one argument", name));
                                return o;
                            }
                            i += 1;
                            args[i].clone()
                        }
                    };
                    let parsed = match raw.parse::<i32>() {
                        Ok(v) => v as i64,
                        Err(_) => {
                            o.error = Some(format!("argument {}: invalid int value: '{}'", name, raw));
                            return o;
                        }
                    };
                    match name {
                        "--state" => o.state = Some(parsed),
                        "--initial-state" => o.initial_state = Some(parsed),
                        "--mock-mode" => o.mock_mode = Some(parsed),
                        _ => o.poll_ms = Some(parsed),
                    }
                }
                _ => {
                    o.error = Some(format!("unrecognized arguments: {}", arg));
                    return o;
                }
            }
            i += 1;
        }
        o
    }
}

fn make_mock(opts: &Options) -> Backend {
    let mut mock = MockHidBackend::new();
    mock.connected = !opts.mock_disconnected;
    mock.fail_writes = opts.mock_fail_writes;
    mock.fail_lookup = opts.mock_fail_lookup;
    mock.writes_path = env_mock_writes_path();
    mock.mode_report = mock_mode_template(opts.mock_mode.unwrap_or(GAME_MODE as i64) as u8);
    mock.mode_present = !opts.mock_mode_missing;
    mock.mode_read_fail = opts.mock_mode_read_fail;
    mock.mode_write_fail = opts.mock_mode_write_fail;
    mock.mode_verify_fail = opts.mock_mode_verify_fail;
    mock.mode_writes_path = env_mode_log_path();
    Backend::Mock(mock)
}

fn run_daemon(opts: &Options, use_mock: bool) -> i32 {
    let initial = opts.initial_state.unwrap_or(0);
    let poll_ms = opts.poll_ms.unwrap_or(1000);
    if !is_valid_state(initial) {
        println!(
            "{{\"event\":\"error\",\"code\":\"invalid-state\",\"message\":\"initial state must be an integer in 0..6\",\"state\":{}}}",
            initial
        );
        println!("{{\"event\":\"exit\",\"reason\":\"invalid-arguments\"}}");
        let _ = io::stdout().flush();
        return EXIT_INVALID;
    }
    let backend = if use_mock { make_mock(opts) } else { Backend::Win(WinHidBackend::new()) };
    let inbox = Arc::new(Inbox::new());
    let _ = SIGNAL_INBOX.set(inbox.clone());
    #[cfg(windows)]
    unsafe {
        let _ = SetConsoleCtrlHandler(Some(ctrl_handler), 1);
    }
    let stdin_inbox = inbox.clone();
    std::thread::spawn(move || {
        let stdin = io::stdin();
        let mut reader = BufReader::new(stdin.lock());
        loop {
            let mut buf: Vec<u8> = Vec::new();
            match reader.read_until(b'\n', &mut buf) {
                Ok(0) => break,
                Ok(_) => {
                    let line = String::from_utf8_lossy(&buf).into_owned();
                    stdin_inbox.push(InboxItem::Line(line));
                }
                Err(_) => break,
            }
        }
        stdin_inbox.push(InboxItem::Eof);
    });
    let mut daemon = Daemon::new(backend, initial, poll_ms, use_mock);
    daemon.run(&inbox)
}

fn run_main() -> i32 {
    let args: Vec<String> = std::env::args_os().skip(1).map(|a| a.to_string_lossy().into_owned()).collect();
    let opts = Options::parse(&args);
    if opts.show_help {
        println!("{}", usage());
        return EXIT_OK;
    }
    if let Some(err) = &opts.error {
        eprintln!("{}", usage());
        eprintln!("mk9_hid.exe: error: {}", err);
        return EXIT_INVALID;
    }
    if let Some(mode) = opts.mock_mode {
        if !(0..=255).contains(&mode) {
            eprintln!("mk9_hid.exe: error: --mock-mode must be an integer in 0..255");
            return EXIT_INVALID;
        }
    }
    let daemon_mode = opts.serve || opts.poll_ms.is_some() || opts.initial_state.is_some();
    if daemon_mode && opts.state.is_some() {
        eprintln!("mk9_hid.exe: error: --state is one-shot only and cannot be combined with --serve/--poll-ms/--initial-state");
        return EXIT_INVALID;
    }
    if let Some(poll_ms) = opts.poll_ms {
        if poll_ms <= 0 {
            eprintln!("mk9_hid.exe: error: --poll-ms must be a positive integer");
            return EXIT_INVALID;
        }
    }
    let use_mock = opts.mock || env_mock_enabled();
    if daemon_mode {
        return run_daemon(&opts, use_mock);
    }
    // one-shot
    let state = match opts.state {
        Some(s) => s,
        None => {
            eprintln!("mk9_hid.exe: error: one-shot mode needs --state N (or use --serve/--poll-ms/--initial-state for daemon mode)");
            return EXIT_INVALID;
        }
    };
    let backend = if use_mock { Some(make_mock(&opts)) } else { None };
    let result = send_state(state, opts.dry_run, backend);
    if opts.json {
        println!("{}", result.to_json());
    } else if result.ok {
        if result.dry_run {
            println!(
                "dry-run: would send state {} report {} (no HID access performed)",
                result.state,
                result.report.as_deref().unwrap_or("")
            );
        } else {
            println!(
                "sent state {} report {} to {}",
                result.state,
                result.report.as_deref().unwrap_or(""),
                result.path.as_deref().unwrap_or("")
            );
        }
    } else {
        eprintln!(
            "error [{}]: {}",
            result.error_code.as_deref().unwrap_or(""),
            result.error.as_deref().unwrap_or("")
        );
    }
    exit_code_for(&result)
}

fn main() {
    process::exit(run_main());
}
