//! AZARK OS Native Hardware Control & Telemetry Engine (`azark-hwctl`).
//! Zero-dependency Rust binary using direct Linux sysfs/procfs reads and dynamic
//! NVML FFI (`libnvidia-ml.so.1`) for sub-millisecond multi-subsystem telemetry
//! and bounded hardware profile control.

use std::env;
use std::ffi::{c_char, c_int, c_uint, c_ulonglong, c_void, CStr, CString};
use std::fs;
use std::io::{self, BufRead, ErrorKind, Write};
use std::mem;
use std::path::{Path, PathBuf};
use std::ptr;
use std::time::Instant;

const RTLD_LAZY: c_int = 1;
const NVML_SUCCESS: c_uint = 0;
const NVML_TEMPERATURE_GPU: c_uint = 0;
const NVML_CLOCK_GRAPHICS: c_uint = 0;
const NVML_CLOCK_MEM: c_uint = 2;
const NVML_THROTTLE_SW_POWER_CAP: c_ulonglong = 0x0000_0000_0000_0004;

#[link(name = "dl")]
extern "C" {
    fn dlopen(filename: *const c_char, flag: c_int) -> *mut c_void;
    fn dlsym(handle: *mut c_void, symbol: *const c_char) -> *mut c_void;
    fn dlclose(handle: *mut c_void) -> c_int;
}

#[repr(C)]
#[derive(Default)]
struct NvmlUtilization {
    gpu: c_uint,
    memory: c_uint,
}

#[repr(C)]
#[derive(Default)]
struct NvmlMemory {
    total: c_ulonglong,
    free: c_ulonglong,
    used: c_ulonglong,
}

type FnNvmlInit = unsafe extern "C" fn() -> c_uint;
type FnNvmlShutdown = unsafe extern "C" fn() -> c_uint;
type FnNvmlGetHandle = unsafe extern "C" fn(c_uint, *mut *mut c_void) -> c_uint;
type FnNvmlGetName = unsafe extern "C" fn(*mut c_void, *mut c_char, c_uint) -> c_uint;
type FnNvmlGetTemp = unsafe extern "C" fn(*mut c_void, c_uint, *mut c_uint) -> c_uint;
type FnNvmlGetUtil = unsafe extern "C" fn(*mut c_void, *mut NvmlUtilization) -> c_uint;
type FnNvmlGetMem = unsafe extern "C" fn(*mut c_void, *mut NvmlMemory) -> c_uint;
type FnNvmlGetPower = unsafe extern "C" fn(*mut c_void, *mut c_uint) -> c_uint;
type FnNvmlGetPowerLimit = unsafe extern "C" fn(*mut c_void, *mut c_uint) -> c_uint;
type FnNvmlGetPowerBounds = unsafe extern "C" fn(*mut c_void, *mut c_uint, *mut c_uint) -> c_uint;
type FnNvmlSetPowerLimit = unsafe extern "C" fn(*mut c_void, c_uint) -> c_uint;
type FnNvmlGetPstate = unsafe extern "C" fn(*mut c_void, *mut c_uint) -> c_uint;
type FnNvmlGetClock = unsafe extern "C" fn(*mut c_void, c_uint, *mut c_uint) -> c_uint;
type FnNvmlGetThrottle = unsafe extern "C" fn(*mut c_void, *mut c_ulonglong) -> c_uint;

struct NvmlSession {
    lib_handle: *mut c_void,
    device: *mut c_void,
    shutdown_fn: Option<FnNvmlShutdown>,
    get_name_fn: Option<FnNvmlGetName>,
    get_temp_fn: Option<FnNvmlGetTemp>,
    get_util_fn: Option<FnNvmlGetUtil>,
    get_mem_fn: Option<FnNvmlGetMem>,
    get_power_fn: Option<FnNvmlGetPower>,
    get_power_limit_fn: Option<FnNvmlGetPowerLimit>,
    get_power_bounds_fn: Option<FnNvmlGetPowerBounds>,
    set_power_limit_fn: Option<FnNvmlSetPowerLimit>,
    get_pstate_fn: Option<FnNvmlGetPstate>,
    get_clock_fn: Option<FnNvmlGetClock>,
    get_throttle_fn: Option<FnNvmlGetThrottle>,
}

unsafe fn load_sym(handle: *mut c_void, name: &str) -> *mut c_void {
    match CString::new(name) {
        Ok(cname) => dlsym(handle, cname.as_ptr()),
        Err(_) => ptr::null_mut(),
    }
}

impl NvmlSession {
    fn open() -> Option<Self> {
        let candidates = ["libnvidia-ml.so.1", "/lib64/libnvidia-ml.so.1", "libnvidia-ml.so"];
        let mut lib_handle: *mut c_void = ptr::null_mut();

        for path in candidates {
            if let Ok(cpath) = CString::new(path) {
                let h = unsafe { dlopen(cpath.as_ptr(), RTLD_LAZY) };
                if !h.is_null() {
                    lib_handle = h;
                    break;
                }
            }
        }
        if lib_handle.is_null() {
            return None;
        }

        unsafe {
            let init_ptr = load_sym(lib_handle, "nvmlInit_v2");
            let handle_ptr = load_sym(lib_handle, "nvmlDeviceGetHandleByIndex_v2");
            if init_ptr.is_null() || handle_ptr.is_null() {
                dlclose(lib_handle);
                return None;
            }

            let init_fn: FnNvmlInit = mem::transmute(init_ptr);
            if init_fn() != NVML_SUCCESS {
                dlclose(lib_handle);
                return None;
            }

            let get_handle_fn: FnNvmlGetHandle = mem::transmute(handle_ptr);
            let mut device: *mut c_void = ptr::null_mut();
            if get_handle_fn(0, &mut device) != NVML_SUCCESS || device.is_null() {
                let sd_ptr = load_sym(lib_handle, "nvmlShutdown");
                if !sd_ptr.is_null() {
                    let sd: FnNvmlShutdown = mem::transmute(sd_ptr);
                    sd();
                }
                dlclose(lib_handle);
                return None;
            }

            let throttle_ptr = {
                let p = load_sym(lib_handle, "nvmlDeviceGetCurrentClocksEventReasons");
                if !p.is_null() {
                    p
                } else {
                    load_sym(lib_handle, "nvmlDeviceGetCurrentClocksThrottleReasons")
                }
            };

            let opt = |p: *mut c_void| !p.is_null();
            let sd = load_sym(lib_handle, "nvmlShutdown");
            let gn = load_sym(lib_handle, "nvmlDeviceGetName");
            let gt = load_sym(lib_handle, "nvmlDeviceGetTemperature");
            let gu = load_sym(lib_handle, "nvmlDeviceGetUtilizationRates");
            let gm = load_sym(lib_handle, "nvmlDeviceGetMemoryInfo");
            let gp = load_sym(lib_handle, "nvmlDeviceGetPowerUsage");
            let gpl = load_sym(lib_handle, "nvmlDeviceGetPowerManagementLimit");
            let gpb = load_sym(lib_handle, "nvmlDeviceGetPowerManagementLimitConstraints");
            let spl = load_sym(lib_handle, "nvmlDeviceSetPowerManagementLimit");
            let gps = load_sym(lib_handle, "nvmlDeviceGetPerformanceState");
            let gck = load_sym(lib_handle, "nvmlDeviceGetClockInfo");

            Some(Self {
                lib_handle,
                device,
                shutdown_fn: if opt(sd) { Some(mem::transmute::<*mut c_void, FnNvmlShutdown>(sd)) } else { None },
                get_name_fn: if opt(gn) { Some(mem::transmute::<*mut c_void, FnNvmlGetName>(gn)) } else { None },
                get_temp_fn: if opt(gt) { Some(mem::transmute::<*mut c_void, FnNvmlGetTemp>(gt)) } else { None },
                get_util_fn: if opt(gu) { Some(mem::transmute::<*mut c_void, FnNvmlGetUtil>(gu)) } else { None },
                get_mem_fn: if opt(gm) { Some(mem::transmute::<*mut c_void, FnNvmlGetMem>(gm)) } else { None },
                get_power_fn: if opt(gp) { Some(mem::transmute::<*mut c_void, FnNvmlGetPower>(gp)) } else { None },
                get_power_limit_fn: if opt(gpl) { Some(mem::transmute::<*mut c_void, FnNvmlGetPowerLimit>(gpl)) } else { None },
                get_power_bounds_fn: if opt(gpb) { Some(mem::transmute::<*mut c_void, FnNvmlGetPowerBounds>(gpb)) } else { None },
                set_power_limit_fn: if opt(spl) { Some(mem::transmute::<*mut c_void, FnNvmlSetPowerLimit>(spl)) } else { None },
                get_pstate_fn: if opt(gps) { Some(mem::transmute::<*mut c_void, FnNvmlGetPstate>(gps)) } else { None },
                get_clock_fn: if opt(gck) { Some(mem::transmute::<*mut c_void, FnNvmlGetClock>(gck)) } else { None },
                get_throttle_fn: if opt(throttle_ptr) {
                    Some(mem::transmute::<*mut c_void, FnNvmlGetThrottle>(throttle_ptr))
                } else {
                    None
                },
            })
        }
    }

    fn read_json(&self) -> String {
        let mut name = String::from("NVIDIA GPU");
        if let Some(f) = self.get_name_fn {
            let mut buf = [0u8; 96];
            if unsafe { f(self.device, buf.as_mut_ptr() as *mut c_char, buf.len() as c_uint) } == NVML_SUCCESS {
                if let Ok(s) = unsafe { CStr::from_ptr(buf.as_ptr() as *const c_char) }.to_str() {
                    name = s.trim().to_string();
                }
            }
        }

        let mut temp_c: u32 = 0;
        if let Some(f) = self.get_temp_fn {
            unsafe { f(self.device, NVML_TEMPERATURE_GPU, &mut temp_c) };
        }

        let mut util = NvmlUtilization::default();
        if let Some(f) = self.get_util_fn {
            unsafe { f(self.device, &mut util) };
        }

        let mut mem_info = NvmlMemory::default();
        if let Some(f) = self.get_mem_fn {
            unsafe { f(self.device, &mut mem_info) };
        }
        let vram_used_mib = mem_info.used / (1024 * 1024);
        let vram_total_mib = mem_info.total / (1024 * 1024);
        let vram_free_mib = mem_info.free / (1024 * 1024);
        let vram_pct = if vram_total_mib > 0 {
            (vram_used_mib as f64 / vram_total_mib as f64) * 100.0
        } else {
            0.0
        };

        let mut power_mw: u32 = 0;
        if let Some(f) = self.get_power_fn {
            unsafe { f(self.device, &mut power_mw) };
        }
        let mut power_limit_mw: u32 = 0;
        if let Some(f) = self.get_power_limit_fn {
            unsafe { f(self.device, &mut power_limit_mw) };
        }

        let mut pstate: u32 = 99;
        if let Some(f) = self.get_pstate_fn {
            unsafe { f(self.device, &mut pstate) };
        }
        let pstate_str = if pstate <= 15 {
            format!("P{}", pstate)
        } else {
            String::from("unknown")
        };

        let mut gr_clk: u32 = 0;
        let mut mem_clk: u32 = 0;
        if let Some(f) = self.get_clock_fn {
            unsafe {
                f(self.device, NVML_CLOCK_GRAPHICS, &mut gr_clk);
                f(self.device, NVML_CLOCK_MEM, &mut mem_clk);
            }
        }

        let mut throttle_mask: c_ulonglong = 0;
        if let Some(f) = self.get_throttle_fn {
            unsafe { f(self.device, &mut throttle_mask) };
        }
        let sw_power_cap = (throttle_mask & NVML_THROTTLE_SW_POWER_CAP) != 0;

        format!(
            concat!(
                "{{\"available\":true,\"name\":\"{}\",\"pstate\":\"{}\",\"temp_c\":{},",
                "\"util_pct\":{},\"mem_util_pct\":{},\"vram_used_mib\":{},\"vram_free_mib\":{},",
                "\"vram_total_mib\":{},\"vram_pct\":{:.1},\"power_w\":{:.2},\"power_limit_w\":{:.1},",
                "\"gr_clock_mhz\":{},\"mem_clock_mhz\":{},\"sw_power_cap\":{}}}"
            ),
            json_escape(&name),
            pstate_str,
            temp_c,
            util.gpu,
            util.memory,
            vram_used_mib,
            vram_free_mib,
            vram_total_mib,
            vram_pct,
            power_mw as f64 / 1000.0,
            power_limit_mw as f64 / 1000.0,
            gr_clk,
            mem_clk,
            sw_power_cap
        )
    }

    fn set_power_limit_watts(&self, watts: f64) -> Result<(f64, f64), String> {
        let set_fn = self
            .set_power_limit_fn
            .ok_or_else(|| "nvmlDeviceSetPowerManagementLimit unavailable".to_string())?;
        let mut prev_mw: u32 = 0;
        if let Some(f) = self.get_power_limit_fn {
            unsafe { f(self.device, &mut prev_mw) };
        }
        let mut min_mw: u32 = 15_000;
        let mut max_mw: u32 = 60_000;
        if let Some(fb) = self.get_power_bounds_fn {
            unsafe { fb(self.device, &mut min_mw, &mut max_mw) };
        }
        let target_mw = (watts * 1000.0).round() as u32;
        if target_mw < min_mw || target_mw > max_mw {
            return Err(format!(
                "Requested {:.1}W outside safe device bounds [{:.1}W, {:.1}W]",
                watts,
                min_mw as f64 / 1000.0,
                max_mw as f64 / 1000.0
            ));
        }
        let rc = unsafe { set_fn(self.device, target_mw) };
        if rc != NVML_SUCCESS {
            return Err(format!("NVML rejected power limit (code={}, root privileges may be required)", rc));
        }
        Ok((prev_mw as f64 / 1000.0, target_mw as f64 / 1000.0))
    }
}

impl Drop for NvmlSession {
    fn drop(&mut self) {
        unsafe {
            if let Some(sd) = self.shutdown_fn {
                sd();
            }
            if !self.lib_handle.is_null() {
                dlclose(self.lib_handle);
            }
        }
    }
}

fn json_escape(input: &str) -> String {
    let mut out = String::with_capacity(input.len() + 4);
    for ch in input.chars() {
        match ch {
            '"' => out.push_str("\\\""),
            '\\' => out.push_str("\\\\"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\t' => out.push_str("\\t"),
            c if (c as u32) < 0x20 => out.push(' '),
            c => out.push(c),
        }
    }
    out
}

fn read_trim(path: &Path) -> Option<String> {
    fs::read_to_string(path).ok().map(|s| s.trim().to_string())
}

fn read_u64(path: &Path) -> Option<u64> {
    read_trim(path)?.parse::<u64>().ok()
}

fn find_amdgpu_device_dir() -> Option<PathBuf> {
    let drm = Path::new("/sys/class/drm");
    for entry in fs::read_dir(drm).ok()? {
        let path = entry.ok()?.path();
        let name = path.file_name()?.to_str()?;
        if !name.starts_with("card") || name.contains('-') {
            continue;
        }
        let dev = path.join("device");
        if let Ok(drv) = fs::read_link(dev.join("driver")) {
            if drv.file_name().and_then(|s| s.to_str()) == Some("amdgpu") {
                return Some(dev);
            }
        }
    }
    None
}

fn read_amd_igpu_json(amd_dev: Option<&Path>) -> String {
    let dev = match amd_dev {
        Some(p) => p,
        None => return String::from("{\"available\":false}"),
    };

    let busy_pct = read_u64(&dev.join("gpu_busy_percent")).unwrap_or(0);
    let vram_used_mib = read_u64(&dev.join("mem_info_vram_used")).unwrap_or(0) / (1024 * 1024);
    let vram_total_mib = read_u64(&dev.join("mem_info_vram_total")).unwrap_or(0) / (1024 * 1024);
    let gtt_used_mib = read_u64(&dev.join("mem_info_gtt_used")).unwrap_or(0) / (1024 * 1024);
    let gtt_total_mib = read_u64(&dev.join("mem_info_gtt_total")).unwrap_or(0) / (1024 * 1024);
    let dpm_level = read_trim(&dev.join("power_dpm_force_performance_level"))
        .unwrap_or_else(|| String::from("unknown"));

    let mut temp_c: f64 = 0.0;
    let mut power_w: f64 = 0.0;
    if let Ok(entries) = fs::read_dir(dev.join("hwmon")) {
        for e in entries.flatten() {
            let hw = e.path();
            if let Some(mt) = read_u64(&hw.join("temp1_input")) {
                temp_c = mt as f64 / 1000.0;
            }
            if let Some(uw) = read_u64(&hw.join("power1_average")).or_else(|| read_u64(&hw.join("power1_input"))) {
                power_w = uw as f64 / 1_000_000.0;
            }
        }
    }

    format!(
        concat!(
            "{{\"available\":true,\"driver\":\"amdgpu\",\"busy_pct\":{},",
            "\"vram_used_mib\":{},\"vram_total_mib\":{},\"gtt_used_mib\":{},\"gtt_total_mib\":{},",
            "\"dpm_level\":\"{}\",\"temp_c\":{:.1},\"power_w\":{:.2}}}"
        ),
        busy_pct,
        vram_used_mib,
        vram_total_mib,
        gtt_used_mib,
        gtt_total_mib,
        json_escape(&dpm_level),
        temp_c,
        power_w
    )
}

fn read_cpu_json() -> String {
    let cpu0 = Path::new("/sys/devices/system/cpu/cpu0/cpufreq");
    let governor = read_trim(&cpu0.join("scaling_governor")).unwrap_or_else(|| String::from("unknown"));
    let epp = read_trim(&cpu0.join("energy_performance_preference")).unwrap_or_else(|| String::from("unknown"));
    let avail = read_trim(&cpu0.join("scaling_available_governors")).unwrap_or_default();

    let mut core_count: u32 = 0;
    let mut freq_sum_khz: u64 = 0;
    if let Ok(entries) = fs::read_dir("/sys/devices/system/cpu") {
        for e in entries.flatten() {
            let name = e.file_name();
            let s = name.to_string_lossy();
            if let Some(rest) = s.strip_prefix("cpu") {
                if !rest.is_empty() && rest.bytes().all(|b| b.is_ascii_digit()) {
                    core_count += 1;
                    if let Some(khz) = read_u64(&e.path().join("cpufreq/scaling_cur_freq")) {
                        freq_sum_khz += khz;
                    }
                }
            }
        }
    }
    let avg_mhz = if core_count > 0 {
        (freq_sum_khz as f64 / core_count as f64) / 1000.0
    } else {
        0.0
    };

    let mut load_1m: f64 = 0.0;
    let mut load_5m: f64 = 0.0;
    if let Some(la) = read_trim(Path::new("/proc/loadavg")) {
        let mut parts = la.split_whitespace();
        load_1m = parts.next().and_then(|v| v.parse().ok()).unwrap_or(0.0);
        load_5m = parts.next().and_then(|v| v.parse().ok()).unwrap_or(0.0);
    }

    let avail_json: Vec<String> = avail
        .split_whitespace()
        .map(|g| format!("\"{}\"", json_escape(g)))
        .collect();

    format!(
        concat!(
            "{{\"cores\":{},\"governor\":\"{}\",\"epp\":\"{}\",\"avg_freq_mhz\":{:.1},",
            "\"load_1m\":{:.2},\"load_5m\":{:.2},\"available_governors\":[{}]}}"
        ),
        core_count,
        json_escape(&governor),
        json_escape(&epp),
        avg_mhz,
        load_1m,
        load_5m,
        avail_json.join(",")
    )
}

fn read_ram_json() -> String {
    let mut mem_total_kb: u64 = 0;
    let mut mem_avail_kb: u64 = 0;
    let mut cached_kb: u64 = 0;
    let mut swap_total_kb: u64 = 0;
    let mut swap_free_kb: u64 = 0;

    if let Ok(text) = fs::read_to_string("/proc/meminfo") {
        for line in text.lines() {
            let mut parts = line.split_whitespace();
            let key = match parts.next() {
                Some(k) => k,
                None => continue,
            };
            let val: u64 = parts.next().and_then(|v| v.parse().ok()).unwrap_or(0);
            match key {
                "MemTotal:" => mem_total_kb = val,
                "MemAvailable:" => mem_avail_kb = val,
                "Cached:" => cached_kb = val,
                "SwapTotal:" => swap_total_kb = val,
                "SwapFree:" => swap_free_kb = val,
                _ => {}
            }
        }
    }

    let used_kb = mem_total_kb.saturating_sub(mem_avail_kb);
    let used_pct = if mem_total_kb > 0 {
        (used_kb as f64 / mem_total_kb as f64) * 100.0
    } else {
        0.0
    };
    let swap_used_kb = swap_total_kb.saturating_sub(swap_free_kb);

    format!(
        concat!(
            "{{\"total_mib\":{},\"used_mib\":{},\"available_mib\":{},\"cached_mib\":{},",
            "\"used_pct\":{:.1},\"swap_total_mib\":{},\"swap_used_mib\":{}}}"
        ),
        mem_total_kb / 1024,
        used_kb / 1024,
        mem_avail_kb / 1024,
        cached_kb / 1024,
        used_pct,
        swap_total_kb / 1024,
        swap_used_kb / 1024
    )
}

fn read_zram_json() -> String {
    let base = Path::new("/sys/block/zram0");
    if !base.exists() {
        return String::from("{\"available\":false}");
    }

    let disksize_mib = read_u64(&base.join("disksize")).unwrap_or(0) / (1024 * 1024);
    let raw_algo = read_trim(&base.join("comp_algorithm")).unwrap_or_default();
    let algo = raw_algo
        .split_whitespace()
        .find(|t| t.starts_with('[') && t.ends_with(']'))
        .map(|t| &t[1..t.len() - 1])
        .unwrap_or("unknown");

    let mut orig_b: u64 = 0;
    let mut compr_b: u64 = 0;
    let mut mem_used_b: u64 = 0;
    let mut mem_max_b: u64 = 0;
    if let Some(mm) = read_trim(&base.join("mm_stat")) {
        let vals: Vec<u64> = mm
            .split_whitespace()
            .filter_map(|t| t.parse::<u64>().ok())
            .collect();
        if vals.len() >= 5 {
            orig_b = vals[0];
            compr_b = vals[1];
            mem_used_b = vals[2];
            mem_max_b = vals[4];
        }
    }

    let ratio = if compr_b > 0 {
        orig_b as f64 / compr_b as f64
    } else {
        1.0
    };

    format!(
        concat!(
            "{{\"available\":true,\"device\":\"zram0\",\"algorithm\":\"{}\",\"disksize_mib\":{},",
            "\"orig_data_mib\":{:.1},\"compr_data_mib\":{:.1},\"mem_used_mib\":{:.1},",
            "\"mem_peak_mib\":{:.1},\"compression_ratio\":{:.2}}}"
        ),
        json_escape(algo),
        disksize_mib,
        orig_b as f64 / (1024.0 * 1024.0),
        compr_b as f64 / (1024.0 * 1024.0),
        mem_used_b as f64 / (1024.0 * 1024.0),
        mem_max_b as f64 / (1024.0 * 1024.0),
        ratio
    )
}

fn collect_full_snapshot(nvml: Option<&NvmlSession>, amd_dev: Option<&Path>) -> String {
    let t0 = Instant::now();
    let nvidia = match nvml {
        Some(n) => n.read_json(),
        None => String::from("{\"available\":false}"),
    };
    let amd_igpu = read_amd_igpu_json(amd_dev);
    let cpu = read_cpu_json();
    let ram = read_ram_json();
    let zram = read_zram_json();
    let collect_us = t0.elapsed().as_micros();

    format!(
        "{{\"engine\":\"azark-hwctl-rust\",\"collect_us\":{},\"nvidia\":{},\"amd_igpu\":{},\"cpu\":{},\"ram\":{},\"zram\":{}}}",
        collect_us, nvidia, amd_igpu, cpu, ram, zram
    )
}

fn write_sysfs_checked(path: &Path, value: &str) -> Result<(), (bool, String)> {
    match fs::write(path, value) {
        Ok(_) => Ok(()),
        Err(e) => {
            let perm = e.kind() == ErrorKind::PermissionDenied;
            Err((perm, format!("{} ({})", e, path.display())))
        }
    }
}

fn handle_apply(args: &[String], nvml: Option<&NvmlSession>, amd_dev: Option<&Path>) -> String {
    if args.is_empty() {
        return String::from("{\"ok\":false,\"error\":\"Missing apply target\"}");
    }
    let target = args[0].as_str();
    let val = args.get(1).map(|s| s.as_str()).unwrap_or("");

    match target {
        "cpu-governor" => {
            if !matches!(val, "performance" | "powersave" | "schedutil") {
                return format!("{{\"ok\":false,\"target\":\"{}\",\"error\":\"Unsupported governor '{}'\"}}", target, json_escape(val));
            }
            let mut updated = 0u32;
            if let Ok(entries) = fs::read_dir("/sys/devices/system/cpu") {
                for e in entries.flatten() {
                    let s = e.file_name().to_string_lossy().to_string();
                    if let Some(rest) = s.strip_prefix("cpu") {
                        if !rest.is_empty() && rest.bytes().all(|b| b.is_ascii_digit()) {
                            let p = e.path().join("cpufreq/scaling_governor");
                            if p.exists() {
                                if let Err((perm, msg)) = write_sysfs_checked(&p, val) {
                                    return format!(
                                        "{{\"ok\":false,\"target\":\"{}\",\"permission_denied\":{},\"error\":\"{}\"}}",
                                        target, perm, json_escape(&msg)
                                    );
                                }
                                updated += 1;
                            }
                        }
                    }
                }
            }
            format!("{{\"ok\":true,\"target\":\"{}\",\"applied\":\"{}\",\"cores_updated\":{}}}", target, val, updated)
        }
        "cpu-epp" => {
            if !matches!(val, "performance" | "balance_performance" | "balance_power" | "power") {
                return format!("{{\"ok\":false,\"target\":\"{}\",\"error\":\"Unsupported EPP '{}'\"}}", target, json_escape(val));
            }
            let mut updated = 0u32;
            if let Ok(entries) = fs::read_dir("/sys/devices/system/cpu") {
                for e in entries.flatten() {
                    let s = e.file_name().to_string_lossy().to_string();
                    if let Some(rest) = s.strip_prefix("cpu") {
                        if !rest.is_empty() && rest.bytes().all(|b| b.is_ascii_digit()) {
                            let p = e.path().join("cpufreq/energy_performance_preference");
                            if p.exists() {
                                if let Err((perm, msg)) = write_sysfs_checked(&p, val) {
                                    return format!(
                                        "{{\"ok\":false,\"target\":\"{}\",\"permission_denied\":{},\"error\":\"{}\"}}",
                                        target, perm, json_escape(&msg)
                                    );
                                }
                                updated += 1;
                            }
                        }
                    }
                }
            }
            format!("{{\"ok\":true,\"target\":\"{}\",\"applied\":\"{}\",\"cores_updated\":{}}}", target, val, updated)
        }
        "amd-dpm" => {
            if !matches!(val, "auto" | "low" | "high") {
                return format!("{{\"ok\":false,\"target\":\"{}\",\"error\":\"Unsupported AMD DPM level '{}'\"}}", target, json_escape(val));
            }
            let dev = match amd_dev {
                Some(d) => d,
                None => return String::from("{\"ok\":false,\"target\":\"amd-dpm\",\"error\":\"amdgpu device not found\"}"),
            };
            let p = dev.join("power_dpm_force_performance_level");
            match write_sysfs_checked(&p, val) {
                Ok(_) => format!("{{\"ok\":true,\"target\":\"amd-dpm\",\"applied\":\"{}\"}}", val),
                Err((perm, msg)) => format!(
                    "{{\"ok\":false,\"target\":\"amd-dpm\",\"permission_denied\":{},\"error\":\"{}\"}}",
                    perm,
                    json_escape(&msg)
                ),
            }
        }
        "nvidia-power-limit" => {
            let watts: f64 = match val.parse() {
                Ok(w) => w,
                Err(_) => return String::from("{\"ok\":false,\"target\":\"nvidia-power-limit\",\"error\":\"Invalid watt number\"}"),
            };
            let n = match nvml {
                Some(s) => s,
                None => return String::from("{\"ok\":false,\"target\":\"nvidia-power-limit\",\"error\":\"NVML unavailable\"}"),
            };
            match n.set_power_limit_watts(watts) {
                Ok((prev_w, applied_w)) => format!(
                    "{{\"ok\":true,\"target\":\"nvidia-power-limit\",\"previous_w\":{:.1},\"applied_w\":{:.1}}}",
                    prev_w, applied_w
                ),
                Err(msg) => format!(
                    "{{\"ok\":false,\"target\":\"nvidia-power-limit\",\"error\":\"{}\"}}",
                    json_escape(&msg)
                ),
            }
        }
        "zram-compact" => {
            let p = Path::new("/sys/block/zram0/compact");
            if !p.exists() {
                return String::from("{\"ok\":false,\"target\":\"zram-compact\",\"error\":\"/sys/block/zram0/compact not present\"}");
            }
            match write_sysfs_checked(p, "1") {
                Ok(_) => String::from("{\"ok\":true,\"target\":\"zram-compact\",\"applied\":\"compacted\"}"),
                Err((perm, msg)) => format!(
                    "{{\"ok\":false,\"target\":\"zram-compact\",\"permission_denied\":{},\"error\":\"{}\"}}",
                    perm,
                    json_escape(&msg)
                ),
            }
        }
        "drop-caches" => {
            if !matches!(val, "1" | "2" | "3") {
                return String::from("{\"ok\":false,\"target\":\"drop-caches\",\"error\":\"Value must be 1, 2, or 3\"}");
            }
            match write_sysfs_checked(Path::new("/proc/sys/vm/drop_caches"), val) {
                Ok(_) => format!("{{\"ok\":true,\"target\":\"drop-caches\",\"applied\":\"{}\"}}", val),
                Err((perm, msg)) => format!(
                    "{{\"ok\":false,\"target\":\"drop-caches\",\"permission_denied\":{},\"error\":\"{}\"}}",
                    perm,
                    json_escape(&msg)
                ),
            }
        }
        _ => format!("{{\"ok\":false,\"error\":\"Unknown apply target '{}'\"}}", json_escape(target)),
    }
}

fn run_bench(iters: usize, nvml: Option<&NvmlSession>, amd_dev: Option<&Path>) -> String {
    // Warmup sample
    let _ = collect_full_snapshot(nvml, amd_dev);
    let mut times_us: Vec<u128> = Vec::with_capacity(iters);
    let t_total = Instant::now();
    for _ in 0..iters {
        let t0 = Instant::now();
        let snap = collect_full_snapshot(nvml, amd_dev);
        std::hint::black_box(snap);
        times_us.push(t0.elapsed().as_micros());
    }
    let total_ms = t_total.elapsed().as_secs_f64() * 1000.0;
    times_us.sort_unstable();
    let min_ms = times_us.first().copied().unwrap_or(0) as f64 / 1000.0;
    let avg_ms = (times_us.iter().sum::<u128>() as f64 / iters.max(1) as f64) / 1000.0;
    let p95_idx = ((iters as f64 * 0.95) as usize).min(iters.saturating_sub(1));
    let p99_idx = ((iters as f64 * 0.99) as usize).min(iters.saturating_sub(1));
    let p95_ms = times_us[p95_idx] as f64 / 1000.0;
    let p99_ms = times_us[p99_idx] as f64 / 1000.0;

    format!(
        "{{\"engine\":\"azark-hwctl-rust\",\"iters\":{},\"total_ms\":{:.2},\"min_ms\":{:.3},\"avg_ms\":{:.3},\"p95_ms\":{:.3},\"p99_ms\":{:.3}}}",
        iters, total_ms, min_ms, avg_ms, p95_ms, p99_ms
    )
}

fn main() {
    let args: Vec<String> = env::args().skip(1).collect();
    let cmd = args.first().map(|s| s.as_str()).unwrap_or("snapshot");

    let nvml = NvmlSession::open();
    let amd_dev = find_amdgpu_device_dir();

    match cmd {
        "snapshot" => {
            println!("{}", collect_full_snapshot(nvml.as_ref(), amd_dev.as_deref()));
        }
        "bench" => {
            let iters: usize = args.get(1).and_then(|s| s.parse().ok()).unwrap_or(100).clamp(1, 5000);
            println!("{}", run_bench(iters, nvml.as_ref(), amd_dev.as_deref()));
        }
        "apply" => {
            println!("{}", handle_apply(&args[1..], nvml.as_ref(), amd_dev.as_deref()));
        }
        "serve" => {
            let stdin = io::stdin();
            let mut stdout = io::stdout().lock();
            for line in stdin.lock().lines().map_while(Result::ok) {
                let trimmed = line.trim();
                if trimmed.is_empty() {
                    continue;
                }
                if trimmed == "quit" || trimmed == "exit" {
                    break;
                }
                let reply = if trimmed == "snapshot" {
                    collect_full_snapshot(nvml.as_ref(), amd_dev.as_deref())
                } else if trimmed == "ping" {
                    String::from("{\"ok\":true,\"pong\":true}")
                } else if let Some(rest) = trimmed.strip_prefix("apply ") {
                    let parts: Vec<String> = rest.split_whitespace().map(String::from).collect();
                    handle_apply(&parts, nvml.as_ref(), amd_dev.as_deref())
                } else {
                    String::from("{\"ok\":false,\"error\":\"Unknown command\"}")
                };
                if writeln!(stdout, "{}", reply).is_err() || stdout.flush().is_err() {
                    break;
                }
            }
        }
        _ => {
            eprintln!("Usage: azark-hwctl [snapshot | serve | bench <iters> | apply <target> [value]]");
            std::process::exit(2);
        }
    }
}
#[cfg(test)]
mod tests {
    use super::*;
    use std::time::{SystemTime, UNIX_EPOCH};

    fn unique_temp_path(label: &str) -> PathBuf {
        let nanos = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map(|d| d.as_nanos())
            .unwrap_or(0);
        std::env::temp_dir().join(format!(
            "azark_hwctl_test_{}_{}_{}.tmp",
            label,
            std::process::id(),
            nanos
        ))
    }

    #[test]
    fn test_json_escape_special_and_control_chars() {
        assert_eq!(json_escape("clean-text_123"), "clean-text_123");
        assert_eq!(
            json_escape("a\"b\\c\nd\re\tf"),
            "a\\\"b\\\\c\\nd\\re\\tf"
        );
        assert_eq!(json_escape("hi\x00\x1f!"), "hi  !");
    }

    #[test]
    fn test_read_trim_and_read_u64() {
        let p = unique_temp_path("read");
        fs::write(&p, "  42000 \n").expect("write temp file");
        assert_eq!(read_trim(&p).as_deref(), Some("42000"));
        assert_eq!(read_u64(&p), Some(42000));

        fs::write(&p, "not_a_number\n").expect("write invalid u64");
        assert_eq!(read_trim(&p).as_deref(), Some("not_a_number"));
        assert_eq!(read_u64(&p), None);

        let _ = fs::remove_file(&p);
        assert_eq!(read_trim(&p), None);
        assert_eq!(read_u64(&p), None);
    }

    #[test]
    fn test_write_sysfs_checked_ok_and_missing_path() {
        let p = unique_temp_path("write");
        assert!(write_sysfs_checked(&p, "performance").is_ok());
        assert_eq!(read_trim(&p).as_deref(), Some("performance"));
        let _ = fs::remove_file(&p);

        let missing = PathBuf::from("/nonexistent_azark_dir_xyz/sysfs_node");
        let err = write_sysfs_checked(&missing, "1").expect_err("missing path must fail");
        assert!(!err.0);
        assert!(!err.1.is_empty());
    }

    #[test]
    fn test_handle_apply_validation_guards() {
        let empty = handle_apply(&[], None, None);
        assert!(empty.contains("\"ok\":false"));
        assert!(!empty.contains('\n'));

        let bad_gov = handle_apply(
            &[String::from("cpu-governor"), String::from("evil\"gov\n")],
            None,
            None,
        );
        assert!(bad_gov.contains("\"ok\":false"));
        assert!(bad_gov.contains("Unsupported governor"));
        assert!(bad_gov.contains("evil\\\"gov\\n"));
        assert!(!bad_gov.contains('\n'));

        let bad_epp = handle_apply(
            &[String::from("cpu-epp"), String::from("turbo_max")],
            None,
            None,
        );
        assert!(bad_epp.contains("\"ok\":false"));
        assert!(bad_epp.contains("Unsupported EPP"));

        let unknown = handle_apply(&[String::from("unknown-target")], None, None);
        assert!(unknown.contains("\"ok\":false"));
    }

    #[test]
    fn test_snapshot_and_subsystems_are_single_line_json() {
        for payload in [
            read_amd_igpu_json(None),
            read_cpu_json(),
            read_ram_json(),
            read_zram_json(),
            collect_full_snapshot(None, None),
        ] {
            assert!(payload.starts_with('{'), "expected JSON object start: {payload}");
            assert!(payload.ends_with('}'), "expected JSON object end: {payload}");
            assert!(!payload.contains('\n'), "NDJSON violation (newline found)");
        }
    }
}
