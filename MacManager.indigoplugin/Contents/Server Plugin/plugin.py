#! /usr/bin/env python
# -*- coding: utf-8 -*-
# MacManager Plugin for Indigo
# Author: Durosity

import indigo
import os
import time
import json
import threading
import subprocess
import signal
import socket
import re
import urllib.request
import urllib.error
from datetime import datetime
import psutil

################################################################################
# CONSTANTS
################################################################################

PLUGIN_ID             = "com.durosity.indigoplugin.macmanager"
PLUGIN_DISPLAY_NAME   = "MacManager"

################################################################################
# SQL LOGGER HISTORY FILTERING
################################################################################
# SQL Logger reads the device sharedProps key "sqlLoggerIgnoreStates": a
# comma-separated list of state IDs it should not store ("*" = ignore all).
# If only ignored states change, SQL Logger writes no history row at all.
# Each entry: deviceTypeId -> (opt-in pluginProp, ignore list when opted out,
#                              ignore list when opted in)

SQL_LOGGER_KEY = "sqlLoggerIgnoreStates"

SQL_LOGGER_IGNORE = {
    "systemMonitor": (
        "sqlLogMetrics",
        "*",
        "displayStatus,uptimeHours",
    ),
    "applicationMonitor": (
        "sqlLogMetrics",
        "cpuPercent,memoryMB,displayStatus",
        "displayStatus",
    ),
    "networkInterface": (
        "sqlLogThroughput",
        "sentMBps,recvMBps,totalSentGB,totalRecvGB,packetsSent,packetsRecv,displayStatus",
        "totalSentGB,totalRecvGB,packetsSent,packetsRecv,displayStatus",
    ),
    "upsMonitor": (
        "sqlLogMetrics",
        "timeRemaining,runtimeMinutes,loadPercent,inputVoltage,inputVoltageMin,inputVoltageMax,inputFrequency,"
        "outputVoltage,outputCurrent,outputFrequency,batteryVoltage,upsTemperature,batteryAgeYears,displayStatus",
        "timeRemaining,displayStatus",
    ),
    "hostPingMonitor": (
        "sqlLogLatency",
        "latencyMs,uptimePercent,consecutiveSuccesses,totalChecks,lastUpTime,displayStatus",
        "uptimePercent,consecutiveSuccesses,totalChecks,lastUpTime,displayStatus",
    ),
}

################################################################################
# LOGGING
################################################################################

def log(message, level="INFO"):
    """Custom logging function with timestamp"""
    indigo.server.log(f"[{datetime.now().strftime('%H:%M:%S')}] {message}", level=level)

################################################################################
# PLUGIN CLASS
################################################################################

class Plugin(indigo.PluginBase):
    
    def __init__(self, plugin_id, plugin_display_name, plugin_version, plugin_prefs):
        super(Plugin, self).__init__(plugin_id, plugin_display_name, plugin_version, plugin_prefs)
        self.debug = plugin_prefs.get("showDebugInfo", False)
        
        # Device tracking
        self.devices              = {}
        self.update_frequencies   = {}
        self.last_update_times    = {}
        
        # State tracking for triggers
        self.volume_mount_states  = {}
        self.app_running_states   = {}
        self.process_running_states = {}
        self.interface_up_states  = {}
        self.wifi_ssid_states     = {}
        self.power_adapter_states = {}
        self.vpn_connected_states = {}
        self.internet_online_states = {}
        self.port_reachable_states  = {}
        self.tm_running_states      = {}
        self.tm_stale_states        = {}
        self.thermal_warning_states = {}
        self.wan_ipv4_states        = {}
        self.wan_ipv6_states        = {}
        self.host_up_states         = {}
        self.ups_flag_states        = {}
        self.ups_comm_errors        = {}
        self.nut_last_error         = ""
        self.speedtest_low_states   = {}
        self.glances_reachable_states = {}
        self.glances_cpu_high_states  = {}
        self.glances_mem_high_states  = {}
        # Per-device counters for sustained-high CPU/memory triggers
        self.glances_cpu_high_counters = {}
        self.glances_mem_high_counters = {}
        self.dns_resolvable_states = {}
        self.dns_ipv4_states       = {}
        self.dns_ipv6_states       = {}

        # WAN lookup throttle tracking (per device id: counter of updates since last WAN refresh)
        self.wan_update_counters = {}

        # Background speed-test threads (per device id)
        self.speedtest_threads = {}
        
        # Delayed trigger tracking
        self.pending_triggers     = {}
        
        # Network tracking for rate calculations
        self.last_net_io          = {}
        self.last_disk_io         = {}
        
        # Caffeinate process tracking
        self.caffeinate_processes = {}
        self.external_caffeinate_detected = False
        
    ########################################
    # PLUGIN LIFECYCLE
    ########################################
    
    def startup(self):
        log(f"{PLUGIN_DISPLAY_NAME} starting up")
        self.debugLog(u"Debug logging enabled")
        
    def shutdown(self):
        log(f"{PLUGIN_DISPLAY_NAME} shutting down")
        
    ########################################
    # DEVICE LIFECYCLE
    ########################################
    
    def deviceStartComm(self, device):
        log(f"Starting device: {device.name}")
        
        # Pick up any states added in Devices.xml since this device was created
        device.stateListOrDisplayStateIdChanged()
        self._apply_sql_logger_ignore(device)
        
        self.devices[device.id]           = device
        
        # Caffeinate devices don't have updateInterval, use default 30s
        if device.deviceTypeId == "caffeinate":
            self.update_frequencies[device.id] = 30
        elif device.deviceTypeId == "hostPingMonitor":
            # Host ping monitor uses checkIntervalSeconds (gap between checks)
            try:
                self.update_frequencies[device.id] = max(1, int(device.pluginProps.get("checkIntervalSeconds", "10")))
            except (TypeError, ValueError):
                self.update_frequencies[device.id] = 10
        else:
            self.update_frequencies[device.id] = int(device.pluginProps.get("updateInterval", "30"))
        
        self.last_update_times[device.id] = 0
        
        # Initialize device based on type
        if device.deviceTypeId == "systemMonitor":
            self.update_system_monitor(device)
        elif device.deviceTypeId == "volumeMonitor":
            self.update_volume_monitor(device)
        elif device.deviceTypeId == "applicationMonitor":
            self.update_application_monitor(device)
        elif device.deviceTypeId == "processMonitor":
            self.update_process_monitor(device)
        elif device.deviceTypeId == "networkInterface":
            self.update_network_interface(device)
        elif device.deviceTypeId == "upsMonitor":
            self.update_ups_monitor(device)
        elif device.deviceTypeId == "caffeinate":
            self.update_caffeinate_monitor(device)
        elif device.deviceTypeId == "batteryMonitor":
            self.update_battery_monitor(device)
        elif device.deviceTypeId == "wifiMonitor":
            self.update_wifi_monitor(device)
        elif device.deviceTypeId == "powerAdapterMonitor":
            self.update_power_adapter_monitor(device)
        elif device.deviceTypeId == "vpnMonitor":
            self.update_vpn_monitor(device)
        elif device.deviceTypeId == "internetMonitor":
            self.update_internet_monitor(device)
        elif device.deviceTypeId == "portMonitor":
            self.update_port_monitor(device)
        elif device.deviceTypeId == "timeMachineMonitor":
            self.update_time_machine_monitor(device)
        elif device.deviceTypeId == "thermalMonitor":
            self.update_thermal_monitor(device)
        elif device.deviceTypeId == "hostPingMonitor":
            self.update_host_ping_monitor(device)
        elif device.deviceTypeId == "speedTest":
            # Don't kick off a speed test on startup — they're expensive.
            # Just show last known state with a sensible status string.
            try:
                device.updateStateOnServer('displayStatus',
                    "Ready (run via action, or wait for scheduled interval)")
                device.updateStateOnServer('isRunning', False)
            except Exception:
                pass
        elif device.deviceTypeId == "glancesRemoteHost":
            self.update_glances_remote_host(device)
        elif device.deviceTypeId == "dnsLookupMonitor":
            self.update_dns_lookup_monitor(device)
            
    def _apply_sql_logger_ignore(self, device):
        """Set sqlLoggerIgnoreStates so SQL Logger skips noisy states.
        Idempotent: only writes to the server when the value differs."""
        rule = SQL_LOGGER_IGNORE.get(device.deviceTypeId)
        if not rule:
            return
        opt_prop, ignore_off, ignore_on = rule
        try:
            opted_in = bool(device.pluginProps.get(opt_prop, False))
            wanted   = ignore_on if opted_in else ignore_off
            props    = device.sharedProps
            if props.get(SQL_LOGGER_KEY, "") != wanted:
                props[SQL_LOGGER_KEY] = wanted
                device.replaceSharedPropsOnServer(props)
                self.debugLog(f"{device.name}: SQL Logger ignore list set to '{wanted}'")
        except Exception as e:
            self.logger.warning(f"{device.name}: could not set SQL Logger ignore list: {e}")
            
    def deviceStopComm(self, device):
        log(f"Stopping device: {device.name}")
        
        if device.id in self.devices:
            del self.devices[device.id]
        if device.id in self.update_frequencies:
            del self.update_frequencies[device.id]
        if device.id in self.last_update_times:
            del self.last_update_times[device.id]
        
        # Per-type state tracking cleanup
        for tracker in (self.internet_online_states, self.port_reachable_states,
                        self.tm_running_states, self.tm_stale_states,
                        self.thermal_warning_states, self.wan_ipv4_states,
                        self.wan_ipv6_states, self.wan_update_counters,
                        self.host_up_states, self.speedtest_low_states,
                        self.speedtest_threads,
                        self.glances_reachable_states,
                        self.glances_cpu_high_states, self.glances_mem_high_states,
                        self.glances_cpu_high_counters, self.glances_mem_high_counters,
                        self.dns_resolvable_states, self.dns_ipv4_states,
                        self.dns_ipv6_states, self.ups_flag_states,
                        self.ups_comm_errors):
            if device.id in tracker:
                del tracker[device.id]
        
        # Cancel any pending triggers tied to this device
        for tkey in list(self.pending_triggers.keys()):
            if f"_{device.id}_" in tkey:
                del self.pending_triggers[tkey]
        
        # Stop caffeinate if this is a caffeinate device
        if device.deviceTypeId == "caffeinate" and device.id in self.caffeinate_processes:
            try:
                process = self.caffeinate_processes[device.id]
                process.terminate()
                process.wait(timeout=5)
                del self.caffeinate_processes[device.id]
                log(f"Stopped caffeinate for device {device.name}")
            except Exception as e:
                log(f"Error stopping caffeinate: {str(e)}", level="ERROR")
            
    ########################################
    # MAIN LOOP
    ########################################
    
    def runConcurrentThread(self):
        try:
            while True:
                current_time = time.time()
                
                # Process pending delayed triggers
                for trigger_key in list(self.pending_triggers.keys()):
                    pending = self.pending_triggers[trigger_key]
                    if current_time >= pending['time']:
                        # Check if the state is still the same (device still unmounted/stopped/down)
                        device_id = pending['device_id']
                        should_fire = False
                        
                        if pending['type'] == 'volume_unmount':
                            should_fire = not self.volume_mount_states.get(device_id, True)
                        elif pending['type'] == 'app_stopped':
                            should_fire = not self.app_running_states.get(device_id, True)
                        elif pending['type'] == 'process_stopped':
                            should_fire = not self.process_running_states.get(device_id, True)
                        elif pending['type'] == 'interface_down':
                            should_fire = not self.interface_up_states.get(device_id, True)
                        elif pending['type'] == 'internet_offline':
                            should_fire = not self.internet_online_states.get(device_id, True)
                        elif pending['type'] == 'port_unreachable':
                            should_fire = not self.port_reachable_states.get(device_id, True)
                        elif pending['type'] == 'host_down':
                            should_fire = not self.host_up_states.get(device_id, True)
                        elif pending['type'] == 'ups_on_battery':
                            should_fire = self.ups_flag_states.get(device_id, {}).get('onBattery', False)
                        elif pending['type'] == 'glances_unreachable':
                            should_fire = not self.glances_reachable_states.get(device_id, True)
                        
                        if should_fire:
                            trigger_name = pending['trigger'].name
                            log(f"Firing delayed trigger '{trigger_name}' for device {device_id}")
                            indigo.trigger.execute(pending['trigger'])
                            
                            # Check if we should repeat
                            repeat_minutes = int(pending['trigger'].pluginProps.get("repeatMinutes", "0"))
                            if repeat_minutes > 0:
                                # Reschedule for next repeat
                                pending['time'] = time.time() + (repeat_minutes * 60)
                                log(f"Rescheduled repeating trigger '{trigger_name}' in {repeat_minutes} minutes")
                            else:
                                del self.pending_triggers[trigger_key]
                        else:
                            log(f"Cancelled delayed trigger for device {device_id} (state changed)")
                            del self.pending_triggers[trigger_key]
                
                for device_id, device in list(self.devices.items()):
                    try:
                        update_freq = self.update_frequencies.get(device_id, 30)
                        last_update = self.last_update_times.get(device_id, 0)
                        
                        if current_time - last_update >= update_freq:
                            if device.deviceTypeId == "systemMonitor":
                                self.update_system_monitor(device)
                            elif device.deviceTypeId == "volumeMonitor":
                                self.update_volume_monitor(device)
                            elif device.deviceTypeId == "applicationMonitor":
                                self.update_application_monitor(device)
                            elif device.deviceTypeId == "processMonitor":
                                self.update_process_monitor(device)
                            elif device.deviceTypeId == "networkInterface":
                                self.update_network_interface(device)
                            elif device.deviceTypeId == "upsMonitor":
                                self.update_ups_monitor(device)
                            elif device.deviceTypeId == "caffeinate":
                                self.update_caffeinate_monitor(device)
                            elif device.deviceTypeId == "batteryMonitor":
                                self.update_battery_monitor(device)
                            elif device.deviceTypeId == "wifiMonitor":
                                self.update_wifi_monitor(device)
                            elif device.deviceTypeId == "powerAdapterMonitor":
                                self.update_power_adapter_monitor(device)
                            elif device.deviceTypeId == "vpnMonitor":
                                self.update_vpn_monitor(device)
                            elif device.deviceTypeId == "internetMonitor":
                                self.update_internet_monitor(device)
                            elif device.deviceTypeId == "portMonitor":
                                self.update_port_monitor(device)
                            elif device.deviceTypeId == "timeMachineMonitor":
                                self.update_time_machine_monitor(device)
                            elif device.deviceTypeId == "thermalMonitor":
                                self.update_thermal_monitor(device)
                            elif device.deviceTypeId == "hostPingMonitor":
                                self.update_host_ping_monitor(device)
                            elif device.deviceTypeId == "speedTest":
                                # Scheduled speed test (only if interval > 0)
                                if update_freq > 0:
                                    self.start_speed_test(device)
                            elif device.deviceTypeId == "glancesRemoteHost":
                                self.update_glances_remote_host(device)
                            elif device.deviceTypeId == "dnsLookupMonitor":
                                self.update_dns_lookup_monitor(device)
                                
                            self.last_update_times[device_id] = current_time
                            
                    except Exception as e:
                        log(f"Error updating device {device.name}: {str(e)}", level="ERROR")
                
                # Check for external caffeinate processes every 30 seconds
                if int(current_time) % 30 == 0:
                    self.check_external_caffeinate()
                
                self.sleep(1)
                
        except self.StopThread:
            pass
            
    ########################################
    # SYSTEM MONITOR UPDATE
    ########################################
    
    def update_system_monitor(self, device):
        try:
            # CPU - get total + breakdown in one shot using cpu_times_percent.
            # The 1-second interval blocks just like the previous cpu_percent call.
            cpu_times             = psutil.cpu_times_percent(interval=1)
            cpu_user              = cpu_times.user
            cpu_system            = cpu_times.system
            cpu_idle              = cpu_times.idle
            cpu_percent           = round(100.0 - cpu_idle, 1)
            
            # Memory
            memory                = psutil.virtual_memory()
            memory_percent        = memory.percent
            memory_used_gb        = memory.used / (1024**3)
            memory_available_gb   = memory.available / (1024**3)
            
            # Swap
            swap                  = psutil.swap_memory()
            swap_percent          = swap.percent
            swap_used_gb          = swap.used / (1024**3)
            
            # Load average (POSIX; macOS supports this natively)
            try:
                load1, load5, load15 = os.getloadavg()
            except (OSError, AttributeError):
                load1 = load5 = load15 = 0.0
            
            # Disk I/O
            disk_io               = psutil.disk_io_counters()
            if device.id in self.last_disk_io:
                last_disk         = self.last_disk_io[device.id]
                time_diff         = time.time() - last_disk['time']
                read_bytes        = disk_io.read_bytes - last_disk['read']
                write_bytes       = disk_io.write_bytes - last_disk['write']
                disk_read_mbps    = (read_bytes / time_diff) / (1024**2)
                disk_write_mbps   = (write_bytes / time_diff) / (1024**2)
            else:
                disk_read_mbps    = 0
                disk_write_mbps   = 0
                
            self.last_disk_io[device.id] = {
                'time': time.time(),
                'read': disk_io.read_bytes,
                'write': disk_io.write_bytes
            }
            
            # Network I/O
            net_io                = psutil.net_io_counters()
            if device.id in self.last_net_io:
                last_net          = self.last_net_io[device.id]
                time_diff         = time.time() - last_net['time']
                sent_bytes        = net_io.bytes_sent - last_net['sent']
                recv_bytes        = net_io.bytes_recv - last_net['recv']
                net_sent_mbps     = (sent_bytes / time_diff) / (1024**2)
                net_recv_mbps     = (recv_bytes / time_diff) / (1024**2)
            else:
                net_sent_mbps     = 0
                net_recv_mbps     = 0
                
            self.last_net_io[device.id] = {
                'time': time.time(),
                'sent': net_io.bytes_sent,
                'recv': net_io.bytes_recv
            }
            
            # Uptime
            boot_time             = psutil.boot_time()
            uptime_hours          = (time.time() - boot_time) / 3600
            
            # Update states
            state_list = [
                {'key': 'cpuPercent',        'value': cpu_percent},
                {'key': 'cpuUserPercent',    'value': round(cpu_user, 1)},
                {'key': 'cpuSystemPercent',  'value': round(cpu_system, 1)},
                {'key': 'cpuIdlePercent',    'value': round(cpu_idle, 1)},
                {'key': 'memoryPercent',     'value': round(memory_percent, 1)},
                {'key': 'memoryUsedGB',      'value': round(memory_used_gb, 2)},
                {'key': 'memoryAvailableGB', 'value': round(memory_available_gb, 2)},
                {'key': 'swapPercent',       'value': round(swap_percent, 1)},
                {'key': 'swapUsedGB',        'value': round(swap_used_gb, 2)},
                {'key': 'loadAverage1',      'value': round(load1, 2)},
                {'key': 'loadAverage5',      'value': round(load5, 2)},
                {'key': 'loadAverage15',     'value': round(load15, 2)},
                {'key': 'diskReadMBps',      'value': round(disk_read_mbps, 2)},
                {'key': 'diskWriteMBps',     'value': round(disk_write_mbps, 2)},
                {'key': 'networkSentMBps',   'value': round(net_sent_mbps, 2)},
                {'key': 'networkRecvMBps',   'value': round(net_recv_mbps, 2)},
                {'key': 'uptimeHours',       'value': round(uptime_hours, 1)},
                {'key': 'displayStatus',     'value': f"CPU: {cpu_percent}% | Mem: {round(memory_percent, 1)}% | Load: {round(load1, 2)}"}
            ]
            
            device.updateStatesOnServer(state_list)
            
        except Exception as e:
            log(f"Error updating system monitor: {str(e)}", level="ERROR")
            device.updateStateOnServer('displayStatus', "Error")
            
    ########################################
    # VOLUME MONITOR UPDATE
    ########################################
    
    def update_volume_monitor(self, device):
        try:
            mount_point = str(device.pluginProps.get("mountPoint", "/Volumes/"))
            
            # Check if volume is mounted
            is_mounted  = os.path.ismount(mount_point)
            
            if is_mounted:
                # Try psutil first
                usage         = psutil.disk_usage(mount_point)
                total_bytes   = usage.total
                free_bytes    = usage.free
                
                # For network shares, psutil often returns incorrect values
                # Fall back to df command for more accurate results
                try:
                    result = subprocess.run(['df', '-k', mount_point], 
                                          capture_output=True, text=True, timeout=5)
                    if result.returncode == 0:
                        lines = result.stdout.strip().split('\n')
                        if len(lines) >= 2:
                            fields = lines[1].split()
                            if len(fields) >= 4:
                                # df -k gives kilobytes
                                df_total = int(fields[1]) * 1024
                                df_avail = int(fields[3]) * 1024
                                
                                # Use df values if they're significantly different (network share detection)
                                if abs(df_total - total_bytes) > (total_bytes * 0.1):  # >10% difference
                                    self.debugLog(f"Using df values for {mount_point} (network share detected)")
                                    total_bytes = df_total
                                    free_bytes  = df_avail
                except Exception as e:
                    self.debugLog(f"df command failed, using psutil values: {str(e)}")
                
                # Check if we should include purgeable space (APFS feature)
                include_purgeable = device.pluginProps.get("includePurgeable", False)
                if include_purgeable:
                    try:
                        # Use diskutil to get container free space + purgeable on APFS volumes
                        result = subprocess.run(['/usr/sbin/diskutil', 'apfs', 'list'],
                                              capture_output=True, text=True, timeout=5)
                        if result.returncode == 0:
                            # Find the container for this mount point
                            in_correct_container = False
                            for line in result.stdout.split('\n'):
                                if mount_point in line:
                                    in_correct_container = True
                                elif 'Container' in line and in_correct_container:
                                    in_correct_container = False
                                
                                if in_correct_container:
                                    if 'Capacity Free' in line or 'Space Free' in line:
                                        self.debugLog(f"  Found APFS line: {line}")
                                        # Try to extract bytes
                                        if '(' in line and 'B' in line:
                                            try:
                                                # Format is usually like "31.7 GB (31743336448 B)"
                                                bytes_part = line.split('(')[1].split('B')[0].strip()
                                                bytes_str = bytes_part.replace(',', '').replace(' ', '')
                                                apfs_free = int(bytes_str)
                                                self.debugLog(f"Parsed APFS free space: {apfs_free} bytes ({apfs_free / (1024**3):.2f} GB)")
                                                free_bytes = apfs_free
                                                break
                                            except (ValueError, IndexError) as parse_error:
                                                self.debugLog(f"Failed to parse APFS bytes: {parse_error}")
                    except Exception as e:
                        self.debugLog(f"diskutil apfs list failed, trying diskutil info: {str(e)}")
                        
                        # Fallback to diskutil info
                        try:
                            result = subprocess.run(['/usr/sbin/diskutil', 'info', mount_point],
                                                  capture_output=True, text=True, timeout=5)
                            if result.returncode == 0:
                                for line in result.stdout.split('\n'):
                                    if 'Container Free Space' in line:
                                        if '(' in line and 'Bytes' in line:
                                            try:
                                                bytes_part = line.split('(')[1].split('Bytes')[0].strip()
                                                bytes_str = bytes_part.replace(',', '').replace(' ', '')
                                                container_free = int(bytes_str)
                                                self.debugLog(f"Parsed container free: {container_free} bytes ({container_free / (1024**3):.2f} GB)")
                                                free_bytes = container_free
                                                break
                                            except (ValueError, IndexError):
                                                pass
                        except Exception as e2:
                            self.debugLog(f"diskutil info also failed: {str(e2)}")
                
                total_gb      = total_bytes / (1024**3)
                free_gb       = free_bytes / (1024**3)
                used_gb       = (total_bytes - free_bytes) / (1024**3)
                percent_used  = ((total_bytes - free_bytes) / total_bytes * 100) if total_bytes > 0 else 0
                
                self.debugLog(f"Volume {mount_point}: total={total_bytes} bytes, free={free_bytes} bytes")
                self.debugLog(f"Volume {mount_point}: total={round(total_gb, 2)} GB, free={round(free_gb, 2)} GB")
                
                status        = f"{round(free_gb, 1)} GB free ({round(percent_used, 1)}% used)"
                
                # Check alert threshold
                alert_threshold = int(device.pluginProps.get("alertThreshold", "90"))
                if percent_used > alert_threshold:
                    log(f"Volume {mount_point} is {round(percent_used, 1)}% full (threshold: {alert_threshold}%)", level="WARNING")
            else:
                total_gb      = 0
                used_gb       = 0
                free_gb       = 0
                percent_used  = 0
                status        = "Not mounted"
                log(f"Volume {mount_point} is not mounted", level="WARNING")
            
            # Check for mount state changes and trigger events
            previous_state = self.volume_mount_states.get(device.id, None)
            if previous_state is not None and previous_state != is_mounted:
                if is_mounted:
                    log(f"Volume {mount_point} has been mounted")
                    # Cancel any pending unmount triggers
                    for trigger_key in list(self.pending_triggers.keys()):
                        if trigger_key.startswith(f"volume_unmount_{device.id}_"):
                            del self.pending_triggers[trigger_key]
                    # Fire mount trigger immediately
                    for trigger in indigo.triggers.iter(filter="self.volumeMounted"):
                        if str(trigger.pluginProps.get("volumeDevice", "")) == str(device.id):
                            indigo.trigger.execute(trigger)
                else:
                    log(f"Volume {mount_point} has been unmounted")
                    # Check for delayed triggers
                    for trigger in indigo.triggers.iter(filter="self.volumeUnmounted"):
                        if str(trigger.pluginProps.get("volumeDevice", "")) == str(device.id):
                            delay_minutes = int(trigger.pluginProps.get("delayMinutes", "0"))
                            if delay_minutes > 0:
                                trigger_key = f"volume_unmount_{device.id}_{trigger.id}"
                                self.pending_triggers[trigger_key] = {
                                    'trigger': trigger,
                                    'time': time.time() + (delay_minutes * 60),
                                    'device_id': device.id,
                                    'type': 'volume_unmount'
                                }
                                log(f"Scheduled volume unmount trigger for {device.name} in {delay_minutes} minutes (will fire at {time.strftime('%H:%M:%S', time.localtime(time.time() + delay_minutes * 60))})")
                            else:
                                indigo.trigger.execute(trigger)
            
            self.volume_mount_states[device.id] = is_mounted
                
            state_list = [
                {'key': 'isMounted', 'value': is_mounted},
                {'key': 'totalGB', 'value': round(total_gb, 2)},
                {'key': 'usedGB', 'value': round(used_gb, 2)},
                {'key': 'freeGB', 'value': round(free_gb, 2)},
                {'key': 'percentUsed', 'value': round(percent_used, 1)},
                {'key': 'displayStatus', 'value': status}
            ]
            
            device.updateStatesOnServer(state_list)
            
        except Exception as e:
            log(f"Error updating volume monitor: {str(e)}", level="ERROR")
            device.updateStateOnServer('displayStatus', "Error")
            
    ########################################
    # APPLICATION MONITOR UPDATE
    ########################################
    
    def update_application_monitor(self, device):
        try:
            app_name   = str(device.pluginProps.get("appName", ""))
            
            if not app_name:
                device.updateStateOnServer('displayStatus', "No app configured")
                return
                
            # Find process
            is_running = False
            pid        = 0
            cpu        = 0
            memory_mb  = 0
            
            for proc in psutil.process_iter(['name', 'pid', 'cpu_percent', 'memory_info']):
                try:
                    if app_name.lower() in proc.info['name'].lower():
                        is_running = True
                        pid        = proc.info['pid']
                        cpu        = proc.cpu_percent(interval=0.1)
                        memory_mb  = proc.info['memory_info'].rss / (1024**2)
                        break
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    continue
                    
            # Auto-restart if configured
            if not is_running and device.pluginProps.get("autoRestart", False):
                log(f"Auto-restarting {app_name}")
                self.launch_application(app_name, device.pluginProps.get("appPath", ""))
                
            if is_running:
                status = f"Running (PID: {pid})"
            else:
                status = "Not running"
            
            # Check for running state changes and trigger events
            previous_state = self.app_running_states.get(device.id, None)
            if previous_state is not None and previous_state != is_running:
                if is_running:
                    log(f"Application {app_name} has started")
                    # Cancel any pending stopped triggers
                    for trigger_key in list(self.pending_triggers.keys()):
                        if trigger_key.startswith(f"app_stopped_{device.id}_"):
                            del self.pending_triggers[trigger_key]
                    # Fire started trigger immediately
                    for trigger in indigo.triggers.iter(filter="self.applicationStarted"):
                        if str(trigger.pluginProps.get("appDevice", "")) == str(device.id):
                            indigo.trigger.execute(trigger)
                else:
                    log(f"Application {app_name} has stopped")
                    for trigger in indigo.triggers.iter(filter="self.applicationStopped"):
                        if str(trigger.pluginProps.get("appDevice", "")) == str(device.id):
                            delay_minutes = int(trigger.pluginProps.get("delayMinutes", "0"))
                            if delay_minutes > 0:
                                trigger_key = f"app_stopped_{device.id}_{trigger.id}"
                                self.pending_triggers[trigger_key] = {
                                    'trigger': trigger,
                                    'time': time.time() + (delay_minutes * 60),
                                    'device_id': device.id,
                                    'type': 'app_stopped'
                                }
                                self.debugLog(f"Scheduled app stopped trigger for {app_name} in {delay_minutes} minutes")
                            else:
                                indigo.trigger.execute(trigger)
            
            self.app_running_states[device.id] = is_running
                
            state_list = [
                {'key': 'onOffState', 'value': is_running},
                {'key': 'isRunning', 'value': is_running},
                {'key': 'pid', 'value': pid},
                {'key': 'cpuPercent', 'value': round(cpu, 1)},
                {'key': 'memoryMB', 'value': round(memory_mb, 1)},
                {'key': 'displayStatus', 'value': status}
            ]
            
            device.updateStatesOnServer(state_list)
            
        except Exception as e:
            log(f"Error updating application monitor: {str(e)}", level="ERROR")
            device.updateStateOnServer('displayStatus', "Error")
            
    ########################################
    # PROCESS MONITOR UPDATE
    ########################################
    
    def update_process_monitor(self, device):
        try:
            process_name   = str(device.pluginProps.get("processName", ""))
            
            if not process_name:
                device.updateStateOnServer('displayStatus', "No process configured")
                return
                
            # Find all matching processes
            process_count  = 0
            total_cpu      = 0
            total_memory   = 0
            
            for proc in psutil.process_iter(['name', 'cpu_percent', 'memory_info']):
                try:
                    if process_name.lower() in proc.info['name'].lower():
                        process_count += 1
                        total_cpu     += proc.cpu_percent(interval=0.1)
                        total_memory  += proc.info['memory_info'].rss / (1024**2)
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    continue
                    
            is_running = process_count > 0
            
            if is_running:
                status = f"{process_count} process(es) running"
            else:
                status = "Not running"
            
            # Check for running state changes and trigger events
            previous_state = self.process_running_states.get(device.id, None)
            if previous_state is not None and previous_state != is_running:
                if is_running:
                    log(f"Process {process_name} has started")
                    # Cancel any pending stopped triggers
                    for trigger_key in list(self.pending_triggers.keys()):
                        if trigger_key.startswith(f"process_stopped_{device.id}_"):
                            del self.pending_triggers[trigger_key]
                    # Fire started trigger immediately
                    for trigger in indigo.triggers.iter(filter="self.processStarted"):
                        if str(trigger.pluginProps.get("processDevice", "")) == str(device.id):
                            indigo.trigger.execute(trigger)
                else:
                    log(f"Process {process_name} has stopped")
                    for trigger in indigo.triggers.iter(filter="self.processStopped"):
                        if str(trigger.pluginProps.get("processDevice", "")) == str(device.id):
                            delay_minutes = int(trigger.pluginProps.get("delayMinutes", "0"))
                            if delay_minutes > 0:
                                trigger_key = f"process_stopped_{device.id}_{trigger.id}"
                                self.pending_triggers[trigger_key] = {
                                    'trigger': trigger,
                                    'time': time.time() + (delay_minutes * 60),
                                    'device_id': device.id,
                                    'type': 'process_stopped'
                                }
                                self.debugLog(f"Scheduled process stopped trigger for {process_name} in {delay_minutes} minutes")
                            else:
                                indigo.trigger.execute(trigger)
            
            self.process_running_states[device.id] = is_running
                
            state_list = [
                {'key': 'isRunning', 'value': is_running},
                {'key': 'processCount', 'value': process_count},
                {'key': 'totalCpuPercent', 'value': round(total_cpu, 1)},
                {'key': 'totalMemoryMB', 'value': round(total_memory, 1)},
                {'key': 'displayStatus', 'value': status}
            ]
            
            device.updateStatesOnServer(state_list)
            
        except Exception as e:
            log(f"Error updating process monitor: {str(e)}", level="ERROR")
            device.updateStateOnServer('displayStatus', "Error")
            
    ########################################
    # NETWORK INTERFACE UPDATE
    ########################################
    
    def update_network_interface(self, device):
        try:
            interface_name = str(device.pluginProps.get("interfaceName", "en0"))
            
            # Get interface stats
            net_if_stats   = psutil.net_if_stats()
            is_up          = interface_name in net_if_stats and net_if_stats[interface_name].isup
            
            if is_up:
                # Get I/O counters for this interface
                net_io_per_nic = psutil.net_io_counters(pernic=True)
                
                if interface_name in net_io_per_nic:
                    io_counters     = net_io_per_nic[interface_name]
                    total_sent_gb   = io_counters.bytes_sent / (1024**3)
                    total_recv_gb   = io_counters.bytes_recv / (1024**3)
                    pkts_sent       = io_counters.packets_sent
                    pkts_recv       = io_counters.packets_recv
                    errs_in         = io_counters.errin
                    errs_out        = io_counters.errout
                    drops_in        = io_counters.dropin
                    drops_out       = io_counters.dropout
                    
                    # Calculate rates
                    if device.id in self.last_net_io:
                        last_net    = self.last_net_io[device.id]
                        time_diff   = time.time() - last_net['time']
                        sent_bytes  = io_counters.bytes_sent - last_net['sent']
                        recv_bytes  = io_counters.bytes_recv - last_net['recv']
                        sent_mbps   = (sent_bytes / time_diff) / (1024**2)
                        recv_mbps   = (recv_bytes / time_diff) / (1024**2)
                    else:
                        sent_mbps   = 0
                        recv_mbps   = 0
                        
                    self.last_net_io[device.id] = {
                        'time': time.time(),
                        'sent': io_counters.bytes_sent,
                        'recv': io_counters.bytes_recv
                    }
                    
                    status = f"Up | ↑ {round(sent_mbps, 2)} MB/s ↓ {round(recv_mbps, 2)} MB/s"
                else:
                    total_sent_gb = 0
                    total_recv_gb = 0
                    sent_mbps     = 0
                    recv_mbps     = 0
                    pkts_sent     = 0
                    pkts_recv     = 0
                    errs_in       = 0
                    errs_out      = 0
                    drops_in      = 0
                    drops_out     = 0
                    status        = "No data"
            else:
                total_sent_gb = 0
                total_recv_gb = 0
                sent_mbps     = 0
                recv_mbps     = 0
                pkts_sent     = 0
                pkts_recv     = 0
                errs_in       = 0
                errs_out      = 0
                drops_in      = 0
                drops_out     = 0
                status        = "Down"
            
            # Check for interface state changes and trigger events
            previous_state = self.interface_up_states.get(device.id, None)
            if previous_state is not None and previous_state != is_up:
                if is_up:
                    log(f"Network interface {interface_name} is up")
                    # Cancel any pending down triggers
                    for trigger_key in list(self.pending_triggers.keys()):
                        if trigger_key.startswith(f"interface_down_{device.id}_"):
                            del self.pending_triggers[trigger_key]
                    # Fire up trigger immediately
                    for trigger in indigo.triggers.iter(filter="self.interfaceUp"):
                        if str(trigger.pluginProps.get("interfaceDevice", "")) == str(device.id):
                            indigo.trigger.execute(trigger)
                else:
                    log(f"Network interface {interface_name} is down")
                    for trigger in indigo.triggers.iter(filter="self.interfaceDown"):
                        if str(trigger.pluginProps.get("interfaceDevice", "")) == str(device.id):
                            delay_minutes = int(trigger.pluginProps.get("delayMinutes", "0"))
                            if delay_minutes > 0:
                                trigger_key = f"interface_down_{device.id}_{trigger.id}"
                                self.pending_triggers[trigger_key] = {
                                    'trigger': trigger,
                                    'time': time.time() + (delay_minutes * 60),
                                    'device_id': device.id,
                                    'type': 'interface_down'
                                }
                                self.debugLog(f"Scheduled interface down trigger for {interface_name} in {delay_minutes} minutes")
                            else:
                                indigo.trigger.execute(trigger)
            
            self.interface_up_states[device.id] = is_up
                
            state_list = [
                {'key': 'isUp',         'value': is_up},
                {'key': 'sentMBps',     'value': round(sent_mbps, 2)},
                {'key': 'recvMBps',     'value': round(recv_mbps, 2)},
                {'key': 'totalSentGB',  'value': round(total_sent_gb, 2)},
                {'key': 'totalRecvGB',  'value': round(total_recv_gb, 2)},
                {'key': 'packetsSent',  'value': pkts_sent},
                {'key': 'packetsRecv',  'value': pkts_recv},
                {'key': 'errorsIn',     'value': errs_in},
                {'key': 'errorsOut',    'value': errs_out},
                {'key': 'dropsIn',      'value': drops_in},
                {'key': 'dropsOut',     'value': drops_out},
                {'key': 'displayStatus','value': status}
            ]
            
            device.updateStatesOnServer(state_list)
            
        except Exception as e:
            log(f"Error updating network interface: {str(e)}", level="ERROR")
            device.updateStateOnServer('displayStatus', "Error")
            
    ########################################
    # UPS MONITOR UPDATE
    ########################################
    
    def update_ups_monitor(self, device):
        try:
            ups_type = str(device.pluginProps.get("upsType", "macos"))
            
            if ups_type == "macos":
                self.update_ups_macos(device)
            elif ups_type == "nut":
                self.update_ups_nut(device)
            elif ups_type == "apcupsd":
                self.update_ups_apcupsd(device)
                
        except Exception as e:
            log(f"Error updating UPS monitor: {str(e)}", level="ERROR")
            device.updateStateOnServer('displayStatus', "Error")
    
    def update_ups_macos(self, device):
        """Update UPS status using macOS pmset"""
        try:
            # Use pmset to get UPS status
            result = subprocess.run(['pmset', '-g', 'ps'], 
                                  capture_output=True, text=True, timeout=5)
            
            if result.returncode == 0:
                output = result.stdout
                
                # Parse pmset output
                on_battery = False
                battery_charge = 0
                time_remaining = "calculating..."
                status = "Unknown"
                
                # Check if on UPS battery
                if "UPS" in output:
                    lines = output.split('\n')
                    for line in lines:
                        if "UPS" in line or "InternalBattery" in line:
                            # Parse line like: "UPS Power	-1		100%; (no estimate)"
                            # or "Now drawing from 'UPS Power'"
                            
                            if "drawing from" in line.lower():
                                if "ups" in line.lower():
                                    on_battery = True
                                    status = "On Battery"
                                else:
                                    on_battery = False
                                    status = "AC Power"
                            
                            # Extract percentage
                            if '%' in line:
                                try:
                                    pct_str = line.split('%')[0].split()[-1]
                                    battery_charge = int(pct_str)
                                except (ValueError, IndexError):
                                    pass
                            
                            # Extract time remaining
                            if '(' in line and ')' in line:
                                time_part = line.split('(')[1].split(')')[0]
                                if 'no estimate' in time_part or 'calculating' in time_part:
                                    time_remaining = "calculating..."
                                else:
                                    time_remaining = time_part
                    
                    # Build display status
                    if on_battery:
                        display_status = f"On Battery | {battery_charge}% | {time_remaining}"
                    else:
                        display_status = f"AC Power | {battery_charge}%"
                    
                    # Check low battery threshold
                    low_battery_threshold = int(device.pluginProps.get("lowBatteryThreshold", "20"))
                    if on_battery and battery_charge < low_battery_threshold:
                        log(f"UPS battery low: {battery_charge}% (threshold: {low_battery_threshold}%)", level="WARNING")
                    
                    state_list = [
                        {'key': 'status', 'value': status},
                        {'key': 'batteryCharge', 'value': battery_charge},
                        {'key': 'timeRemaining', 'value': time_remaining},
                        {'key': 'onBattery', 'value': on_battery},
                        {'key': 'displayStatus', 'value': display_status}
                    ]
                    
                    device.updateStatesOnServer(state_list)
                else:
                    device.updateStateOnServer('displayStatus', "No UPS detected")
            else:
                device.updateStateOnServer('displayStatus', "Error reading UPS status")
                
        except Exception as e:
            log(f"Error updating macOS UPS: {str(e)}", level="ERROR")
            device.updateStateOnServer('displayStatus', "Error")
    
    ########################################
    # UPS (NUT / apcupsd) — shared processing
    ########################################

    # apcupsd STATUS words -> NUT-style flags
    APCUPSD_FLAG_MAP = {
        "ONLINE": "OL", "ONBATT": "OB", "LOWBATT": "LB", "REPLACEBATT": "RB",
        "OVERLOAD": "OVER", "TRIM": "TRIM", "BOOST": "BOOST", "CAL": "CAL",
        "COMMLOST": "COMMLOST", "SHUTTING": "FSD", "NOBATT": "NOBATT",
    }

    # apcupsd SELFTEST codes -> readable result
    APCUPSD_SELFTEST_MAP = {
        "OK": "OK", "NO": "No test", "BT": "Failed (battery capacity)",
        "NG": "Failed (overload)", "IP": "In progress",
    }

    @staticmethod
    def _ups_num(value):
        """Extract the first number from a value like '241.90' or '13.0 Percent'."""
        if value is None:
            return None
        m = re.search(r"-?\d+(?:\.\d+)?", str(value))
        if not m:
            return None
        try:
            return float(m.group(0))
        except ValueError:
            return None

    @staticmethod
    def _ups_parse_date(value):
        """Parse the date formats NUT/apcupsd use. Returns a date or None.
        APC units report US-style mm/dd/yy (battery.date) and mm/dd/yyyy (ups.test.date)."""
        if not value:
            return None
        text = str(value).strip()
        candidates = [text, text.split()[0]] if text.split() else [text]
        formats = ("%m/%d/%y", "%m/%d/%Y", "%Y-%m-%d", "%Y/%m/%d",
                   "%Y-%m-%d %H:%M:%S %z", "%a %b %d %H:%M:%S %Z %Y")
        for cand in candidates:
            for fmt in formats:
                try:
                    return datetime.strptime(cand, fmt).date()
                except ValueError:
                    continue
        return None

    def _ups_normalise_nut(self, d):
        status = d.get("ups.status", "UNKNOWN")
        runtime = self._ups_num(d.get("battery.runtime"))
        return {
            "status":      status,
            "flags":       set(status.upper().split()),
            "charge":      self._ups_num(d.get("battery.charge")),
            "runtime_sec": runtime,
            "load":        self._ups_num(d.get("ups.load")),
            "in_v":        self._ups_num(d.get("input.voltage")),
            "in_vmin":     self._ups_num(d.get("input.voltage.minimum")),
            "in_vmax":     self._ups_num(d.get("input.voltage.maximum")),
            "in_freq":     self._ups_num(d.get("input.frequency")),
            "out_v":       self._ups_num(d.get("output.voltage")),
            "out_i":       self._ups_num(d.get("output.current")),
            "out_freq":    self._ups_num(d.get("output.frequency")),
            "batt_v":      self._ups_num(d.get("battery.voltage")),
            "temp":        self._ups_num(d.get("ups.temperature")),
            "xfer_reason": d.get("input.transfer.reason"),
            "batt_date":   d.get("battery.date") or d.get("battery.mfr.date"),
            "test_result": d.get("ups.test.result"),
            "test_date":   d.get("ups.test.date"),
            "model":       d.get("ups.model") or d.get("device.model"),
            "serial":      d.get("ups.serial") or d.get("device.serial"),
            "firmware":    d.get("ups.firmware"),
            "mfr":         d.get("ups.mfr") or d.get("device.mfr"),
        }

    def _ups_normalise_apcupsd(self, d):
        status = d.get("STATUS", "UNKNOWN")
        flags = set()
        for word in status.upper().split():
            if word in self.APCUPSD_FLAG_MAP:
                flags.add(self.APCUPSD_FLAG_MAP[word])
        minutes = self._ups_num(d.get("TIMELEFT"))
        selftest = d.get("SELFTEST")
        if selftest is not None:
            selftest = self.APCUPSD_SELFTEST_MAP.get(selftest.strip().upper(), selftest)
        return {
            "status":      status,
            "flags":       flags,
            "charge":      self._ups_num(d.get("BCHARGE")),
            "runtime_sec": minutes * 60 if minutes is not None else None,
            "load":        self._ups_num(d.get("LOADPCT")),
            "in_v":        self._ups_num(d.get("LINEV")),
            "in_vmin":     self._ups_num(d.get("MINLINEV")),
            "in_vmax":     self._ups_num(d.get("MAXLINEV")),
            "in_freq":     self._ups_num(d.get("LINEFREQ")),
            "out_v":       self._ups_num(d.get("OUTPUTV")),
            "out_i":       None,
            "out_freq":    None,
            "batt_v":      self._ups_num(d.get("BATTV")),
            "temp":        self._ups_num(d.get("ITEMP")),
            "xfer_reason": d.get("LASTXFER"),
            "batt_date":   d.get("BATTDATE"),
            "test_result": selftest,
            "test_date":   d.get("LASTSTEST"),
            "model":       d.get("MODEL"),
            "serial":      d.get("SERIALNO"),
            "firmware":    d.get("FIRMWARE"),
            "mfr":         "APC" if d.get("MODEL") else None,
        }

    def _ups_apply(self, device, u, label):
        """Turn normalised UPS data into device states, display text and triggers."""
        flags   = u["flags"]
        charge  = u["charge"] if u["charge"] is not None else 0.0
        runtime = u["runtime_sec"]

        # Only OB means running on battery. APC units briefly report DISCHRG while
        # still on mains (battery top-up/float cycle), which is not a power event.
        on_battery  = "OB" in flags
        discharging = "DISCHRG" in flags
        output_off  = "OFF" in flags
        overload    = "OVER" in flags
        replace_flg = "RB" in flags
        on_bypass   = "BYPASS" in flags
        charging    = "CHRG" in flags

        try:
            low_threshold = float(device.pluginProps.get("lowBatteryThreshold", "20"))
        except (TypeError, ValueError):
            low_threshold = 20.0
        low_battery = "LB" in flags or charge < low_threshold

        if "TRIM" in flags:
            regulation = "Trim"
        elif "BOOST" in flags:
            regulation = "Boost"
        else:
            regulation = "None"

        # Battery age
        batt_date = self._ups_parse_date(u["batt_date"])
        batt_age = None
        if batt_date:
            batt_age = round((datetime.now().date() - batt_date).days / 365.25, 1)
        try:
            replace_years = float(device.pluginProps.get("batteryReplaceYears", "4"))
        except (TypeError, ValueError):
            replace_years = 4.0
        age_warning = bool(batt_age is not None and replace_years > 0 and batt_age >= replace_years)

        # Self-test
        test_result = (u["test_result"] or "").strip()
        tr = test_result.lower()
        test_failed = bool(tr) and any(w in tr for w in ("fail", "error", "warning", "invalid"))
        if tr in ("ok", "done and passed", "no test", "no test initiated", "in progress"):
            test_failed = False
        test_date = self._ups_parse_date(u["test_date"])

        # Readable status
        words = []
        if output_off:
            words.append("Output off")
        elif on_battery:
            words.append("On battery")
        elif on_bypass:
            words.append("On bypass")
        elif "OL" in flags:
            words.append("Online")
        if charging:
            words.append("Charging")
        elif discharging and not on_battery:
            words.append("Discharging")
        if "LB" in flags:
            words.append("Low battery")
        if replace_flg:
            words.append("Replace battery")
        if overload:
            words.append("Overload")
        if regulation == "Trim":
            words.append("Trimming voltage")
        elif regulation == "Boost":
            words.append("Boosting voltage")
        if "CAL" in flags:
            words.append("Calibrating")
        if "FSD" in flags:
            words.append("Forced shutdown")
        if "COMMLOST" in flags:
            words.append("Comms lost")
        status_text = ", ".join(words) if words else u["status"]

        time_remaining = f"{int(runtime / 60)} min" if runtime and runtime > 0 else "calculating..."

        if output_off:
            display = f"Output Off | {round(charge, 1)}%"
        elif on_battery:
            display = f"On Battery | {round(charge, 1)}% | {time_remaining}"
        elif on_bypass:
            display = f"On Bypass | {round(charge, 1)}%"
        else:
            display = f"Online | {round(charge, 1)}%"
        if overload:
            display += " | Overload"
        if low_battery and not output_off:
            display += " | Low Battery"
        if replace_flg or age_warning:
            display += " | Replace Battery"

        states = [
            {"key": "status",            "value": u["status"]},
            {"key": "statusText",        "value": status_text},
            {"key": "batteryCharge",     "value": round(charge, 1)},
            {"key": "timeRemaining",     "value": time_remaining},
            {"key": "onBattery",         "value": on_battery},
            {"key": "lowBattery",        "value": low_battery},
            {"key": "replaceBattery",    "value": replace_flg},
            {"key": "outputOff",         "value": output_off},
            {"key": "overload",          "value": overload},
            {"key": "onBypass",          "value": on_bypass},
            {"key": "charging",          "value": charging},
            {"key": "voltageRegulation", "value": regulation},
            {"key": "batteryAgeWarning", "value": age_warning},
            {"key": "selfTestFailed",    "value": test_failed},
            {"key": "displayStatus",     "value": display},
        ]
        numeric = (
            ("runtimeMinutes",  round(runtime / 60, 1) if runtime is not None else None),
            ("loadPercent",     u["load"]),
            ("inputVoltage",    u["in_v"]),
            ("inputVoltageMin", u["in_vmin"]),
            ("inputVoltageMax", u["in_vmax"]),
            ("inputFrequency",  u["in_freq"]),
            ("outputVoltage",   u["out_v"]),
            ("outputCurrent",   u["out_i"]),
            ("outputFrequency", u["out_freq"]),
            ("batteryVoltage",  u["batt_v"]),
            ("upsTemperature",  u["temp"]),
            ("batteryAgeYears", batt_age),
        )
        for key, val in numeric:
            if val is not None:
                states.append({"key": key, "value": round(float(val), 2)})
        text = (
            ("lastTransferReason", u["xfer_reason"]),
            ("batteryDate",        batt_date.isoformat() if batt_date else u["batt_date"]),
            ("selfTestResult",     test_result or None),
            ("selfTestDate",       test_date.isoformat() if test_date else u["test_date"]),
            ("model",              u["model"]),
            ("serialNumber",       u["serial"]),
            ("firmware",           u["firmware"]),
            ("manufacturer",       u["mfr"]),
        )
        for key, val in text:
            if val is not None:
                states.append({"key": key, "value": str(val).strip()})

        device.updateStatesOnServer(states)

        # Edge-detected logging and triggers. The first poll after start only records state.
        current = {
            "onBattery": on_battery, "lowBattery": low_battery,
            "replace": replace_flg or age_warning, "overload": overload,
            "outputOff": output_off, "testFailed": test_failed,
        }
        prev = self.ups_flag_states.get(device.id)
        self.ups_flag_states[device.id] = current
        if prev is None:
            return

        def rising(key):
            return current[key] and not prev.get(key, False)

        if rising("onBattery"):
            log(f"UPS '{label}' is on battery ({round(charge, 1)}%, {time_remaining})", level="WARNING")
            for trigger in indigo.triggers.iter(filter="self.upsOnBattery"):
                if str(trigger.pluginProps.get("upsDevice", "")) == str(device.id):
                    try:
                        delay = int(trigger.pluginProps.get("delayMinutes", "0"))
                        repeat = int(trigger.pluginProps.get("repeatMinutes", "0"))
                    except (TypeError, ValueError):
                        delay, repeat = 0, 0
                    self._fire_delayed_or_immediate(device, trigger, "ups_on_battery", delay, repeat)
        elif prev.get("onBattery") and not on_battery:
            log(f"UPS '{label}' is back on mains power")
            for tkey in list(self.pending_triggers.keys()):
                if tkey.startswith(f"ups_on_battery_{device.id}_"):
                    del self.pending_triggers[tkey]
            self._ups_fire(device, "self.upsOnMains")

        if rising("lowBattery"):
            log(f"UPS '{label}' battery low: {round(charge, 1)}% (threshold: {low_threshold:g}%)", level="WARNING")
            self._ups_fire(device, "self.upsLowBattery")
        if rising("replace"):
            reason = "UPS reports replace battery" if replace_flg else f"battery is {batt_age} years old"
            log(f"UPS '{label}' battery needs replacing ({reason})", level="WARNING")
            self._ups_fire(device, "self.upsReplaceBattery")
        if rising("overload"):
            log(f"UPS '{label}' is overloaded ({u['load']}% load)", level="WARNING")
            self._ups_fire(device, "self.upsOverload")
        if rising("outputOff"):
            log(f"UPS '{label}' output is off", level="WARNING")
            self._ups_fire(device, "self.upsOutputOff")
        if rising("testFailed"):
            log(f"UPS '{label}' self-test result: {test_result}", level="WARNING")
            self._ups_fire(device, "self.upsSelfTestFailed")

    def _ups_fire(self, device, event_filter):
        for trigger in indigo.triggers.iter(filter=event_filter):
            if str(trigger.pluginProps.get("upsDevice", "")) == str(device.id):
                indigo.trigger.execute(trigger)

    def _ups_comm_error(self, device, label, error):
        """NUT/apcupsd gave no data. Log once per episode, keep last-known readings."""
        stale = "DATA-STALE" in error.upper()
        prev = self.ups_comm_errors.get(device.id)
        self.ups_comm_errors[device.id] = error
        if prev != error:
            if stale:
                log(f"UPS '{label}': NUT reports DATA-STALE - the NUT driver isn't receiving data from the UPS. "
                    f"States keep their last values until it recovers.", level="WARNING")
            else:
                log(f"UPS '{label}': {error}", level="ERROR")
        device.updateStatesOnServer([
            {"key": "dataStale",     "value": True},
            {"key": "commError",     "value": error},
            {"key": "displayStatus", "value": "Data Stale" if stale else "No Data"},
        ])
        if prev is None:
            self._ups_fire(device, "self.upsDataUnavailable")

    def _ups_comm_ok(self, device, label):
        if device.id in self.ups_comm_errors:
            del self.ups_comm_errors[device.id]
            log(f"UPS '{label}': data available again")
            self._ups_fire(device, "self.upsDataRestored")
        if device.states.get("dataStale", False) or device.states.get("commError", ""):
            device.updateStatesOnServer([
                {"key": "dataStale", "value": False},
                {"key": "commError", "value": ""},
            ])

    def update_ups_nut(self, device):
        """Update UPS status using NUT"""
        try:
            ups_host = str(device.pluginProps.get("upsHost", "localhost"))
            ups_port = int(device.pluginProps.get("upsPort", "3493"))
            ups_name = str(device.pluginProps.get("upsName", ""))

            if not ups_name:
                device.updateStateOnServer('displayStatus', "No UPS name configured")
                return

            ups_data = self.query_nut_server(ups_host, ups_port, ups_name)
            if ups_data:
                self._ups_comm_ok(device, ups_name)
                self._ups_apply(device, self._ups_normalise_nut(ups_data), ups_name)
            else:
                self._ups_comm_error(device, ups_name, self.nut_last_error or "no data from NUT server")

        except Exception as e:
            log(f"Error updating NUT UPS: {str(e)}", level="ERROR")
            device.updateStateOnServer('displayStatus', "Error")

    def query_nut_server(self, host, port, ups_name):
        """Query NUT server for UPS data. On failure returns None and leaves the
        reason in self.nut_last_error (logged once per episode by the caller)."""
        self.nut_last_error = ""
        try:
            self.debugLog(f"Connecting to NUT server at {host}:{port} for UPS '{ups_name}'")
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.settimeout(10)  # Increased timeout for slower responses
            sock.connect((host, port))
            
            # Request UPS variables
            command = f"LIST VAR {ups_name}\n"
            self.debugLog(f"Sending command: {command.strip()}")
            sock.sendall(command.encode())
            
            response = ""
            sock.settimeout(2)  # Shorter timeout for individual recv calls
            try:
                while True:
                    data = sock.recv(4096).decode('utf-8', errors='ignore')
                    if not data:
                        break
                    response += data
                    if "END LIST VAR" in response:
                        break
                    # Also check for error responses
                    if "ERR" in response[:50]:  # Check beginning of response
                        break
            except socket.timeout:
                # Timeout on recv is ok if we got some data
                if not response:
                    raise
            
            sock.close()
            
            self.debugLog(f"NUT response length: {len(response)} bytes")
            if response:
                self.debugLog(f"NUT response preview: {response[:200]}")
            
            # Check for errors
            if response.startswith("ERR"):
                self.nut_last_error = response.strip()
                return None
            
            # Parse response
            ups_data = {}
            if not response:
                self.nut_last_error = "no response from NUT server"
            for line in response.split('\n'):
                if line.startswith('VAR'):
                    parts = line.split('"')
                    if len(parts) >= 3:
                        var_name = parts[0].split()[2]
                        var_value = parts[1]
                        ups_data[var_name] = var_value
            
            self.debugLog(f"Parsed {len(ups_data)} variables from NUT")
            return ups_data if ups_data else None
            
        except socket.timeout:
            self.nut_last_error = f"connection timeout to {host}:{port}"
            return None
        except ConnectionRefusedError:
            self.nut_last_error = f"connection refused at {host}:{port} - is NUT running?"
            return None
        except Exception as e:
            self.nut_last_error = f"error querying {host}:{port}: {e}"
            return None
    
    def update_ups_apcupsd(self, device):
        """Update UPS status using apcupsd"""
        try:
            ups_host = str(device.pluginProps.get("upsHost", "localhost"))
            ups_port = int(device.pluginProps.get("apcupsdPort", "3551"))

            ups_data = self.query_apcupsd_server(ups_host, ups_port)
            if ups_data:
                label = ups_data.get("UPSNAME") or ups_host
                self._ups_comm_ok(device, label)
                self._ups_apply(device, self._ups_normalise_apcupsd(ups_data), label)
            else:
                self._ups_comm_error(device, ups_host, f"no data from apcupsd at {ups_host}:{ups_port}")

        except Exception as e:
            log(f"Error updating apcupsd UPS: {str(e)}", level="ERROR")
            device.updateStateOnServer('displayStatus', "Error")

    def query_apcupsd_server(self, host, port):
        """Query apcupsd's NIS server. Each record is prefixed with a 2-byte length;
        a zero-length record ends the response."""
        try:
            sock = socket.create_connection((host, port), timeout=5)
            sock.sendall(b'\x00\x06status')

            buf = b""
            while True:
                data = sock.recv(4096)
                if not data:
                    break
                buf += data
                if b"\x00\x00" in buf[-4:] or len(buf) > 65536:
                    break
            sock.close()

            ups_data = {}
            pos = 0
            while pos + 2 <= len(buf):
                length = int.from_bytes(buf[pos:pos + 2], "big")
                pos += 2
                if length == 0:
                    break
                record = buf[pos:pos + length].decode('latin-1', errors='ignore')
                pos += length
                if ':' in record:
                    key, value = record.split(':', 1)
                    ups_data[key.strip()] = value.strip()

            return ups_data if ups_data else None

        except Exception as e:
            self.debugLog(f"Error querying apcupsd server: {str(e)}")
            return None

    def nut_instant_command(self, host, port, ups_name, username, password, command):
        """Send a NUT instant command (INSTCMD). Returns (ok, message)."""
        sock = socket.create_connection((host, port), timeout=10)
        reader = sock.makefile("r", encoding="utf-8", errors="ignore")

        def send(line):
            sock.sendall((line + "\n").encode())
            return reader.readline().strip()

        try:
            reply = send(f"USERNAME {username}")
            if not reply.startswith("OK"):
                return False, f"username rejected ({reply})"
            reply = send(f"PASSWORD {password}")
            if not reply.startswith("OK"):
                return False, f"password rejected ({reply})"
            reply = send(f"INSTCMD {ups_name} {command}")
            ok = reply.startswith("OK")
            try:
                send("LOGOUT")
            except Exception:
                pass
            return ok, reply
        finally:
            try:
                reader.close()
                sock.close()
            except Exception:
                pass

    def _ups_command_action(self, device, command, description):
        try:
            props = device.pluginProps
            if props.get("upsType", "macos") != "nut":
                log(f"{device.name}: '{description}' is only available for NUT UPS devices", level="ERROR")
                return
            username = str(props.get("nutUsername", "")).strip()
            password = str(props.get("nutPassword", ""))
            if not username:
                log(f"{device.name}: set a NUT username and password in the device config to send UPS commands", level="ERROR")
                return
            ok, reply = self.nut_instant_command(
                str(props.get("upsHost", "localhost")), int(props.get("upsPort", "3493")),
                str(props.get("upsName", "")), username, password, command)
            if ok:
                log(f"{device.name}: {description} started")
            else:
                log(f"{device.name}: {description} failed: {reply}", level="ERROR")
        except Exception as e:
            log(f"{device.name}: {description} failed: {e}", level="ERROR")

    def upsBatteryTest(self, action, device):
        self._ups_command_action(device, "test.battery.start", "battery self-test")

    def upsPanelTest(self, action, device):
        self._ups_command_action(device, "test.panel.start", "front panel test")

    def upsResetMinMax(self, action, device):
        self._ups_command_action(device, "reset.input.minmax", "input voltage min/max reset")

    def upsUpdateNow(self, action, device):
        try:
            self.update_ups_monitor(device)
            self.last_update_times[device.id] = time.time()
        except Exception as e:
            log(f"{device.name}: UPS update failed: {e}", level="ERROR")

    ########################################
    # ACTION HANDLERS
    ########################################
    
    def actionControlDevice(self, action, device):
        # Handle device on/off actions for Application Monitor
        if device.deviceTypeId == "applicationMonitor":
            app_name = str(device.pluginProps.get("appName", ""))
            app_path = str(device.pluginProps.get("appPath", ""))
            force_quit = device.pluginProps.get("forceQuit", False)
            
            if action.deviceAction == indigo.kDeviceAction.TurnOn:
                # Launch the application
                self.launch_application(app_name, app_path, wait=False)
                log(f"Launching application: {app_name}")
            elif action.deviceAction == indigo.kDeviceAction.TurnOff:
                # Quit the application
                self.quit_application(app_name, force=force_quit)
                log(f"Quitting application: {app_name}")
            elif action.deviceAction == indigo.kDeviceAction.Toggle:
                # Toggle the application
                if device.states.get("onOffState", False):
                    self.quit_application(app_name, force=force_quit)
                    log(f"Quitting application: {app_name}")
                else:
                    self.launch_application(app_name, app_path, wait=False)
                    log(f"Launching application: {app_name}")
        
        # Handle caffeinate device
        elif device.deviceTypeId == "caffeinate":
            if action.deviceAction == indigo.kDeviceAction.TurnOn:
                self.start_caffeinate(device)
            elif action.deviceAction == indigo.kDeviceAction.TurnOff:
                self.stop_caffeinate(device)
            elif action.deviceAction == indigo.kDeviceAction.Toggle:
                if device.states.get("onOffState", False):
                    self.stop_caffeinate(device)
                else:
                    self.start_caffeinate(device)
        
    def launchApplication(self, action, device):
        # Get app name and path from the selected device
        app_name = str(device.pluginProps.get("appName", ""))
        app_path = str(device.pluginProps.get("appPath", ""))
        
        if not app_name:
            log("No application name configured for this device", level="ERROR")
            return
        
        self.launch_application(app_name, app_path, wait=False)
        
    def quitApplication(self, action, device):
        # Get app name from the selected device
        app_name = str(device.pluginProps.get("appName", ""))
        
        if not app_name:
            log("No application name configured for this device", level="ERROR")
            return
            
        force_quit = action.props.get("forceQuit", False)
        
        try:
            if force_quit:
                cmd = ["killall", "-9", app_name]
            else:
                cmd = ["osascript", "-e", f'quit app "{app_name}"']
                
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
            
            if result.returncode == 0:
                log(f"Quit application: {app_name}")
                
                # Handle relaunch if specified
                relaunch_after = int(action.props.get("relaunchAfter", "0"))
                if relaunch_after > 0:
                    app_path = str(device.pluginProps.get("appPath", ""))
                    
                    log(f"Will relaunch {app_name} in {relaunch_after} seconds")
                    # Schedule relaunch using threading
                    import threading
                    def delayed_relaunch():
                        time.sleep(relaunch_after)
                        log(f"Relaunching {app_name}")
                        self.launch_application(app_name, app_path, wait=False)
                    
                    threading.Thread(target=delayed_relaunch, daemon=True).start()
            else:
                log(f"Failed to quit application {app_name}: {result.stderr}", level="ERROR")
                
        except Exception as e:
            log(f"Error quitting application: {str(e)}", level="ERROR")
            
    def restartApplication(self, action):
        app_name  = str(action.props.get("appName", ""))
        wait_time = int(action.props.get("waitTime", "2"))
        
        # Quit the app
        quit_action = indigo.Dict()
        quit_action['props'] = {'appName': app_name, 'forceQuit': False}
        self.quitApplication(quit_action)
        
        # Wait
        time.sleep(wait_time)
        
        # Launch the app
        launch_action = indigo.Dict()
        launch_action['props'] = {'appName': app_name, 'appPath': '', 'waitForLaunch': True}
        self.launchApplication(launch_action)
        
    def killProcess(self, action):
        kill_by      = str(action.props.get("killBy", "name"))
        process_name = str(action.props.get("processName", ""))
        process_pid  = str(action.props.get("processPid", ""))
        sig          = str(action.props.get("signal", "TERM"))
        
        try:
            if kill_by == "pid" and process_pid:
                pid = int(process_pid)
                os.kill(pid, getattr(signal, f"SIG{sig}"))
                log(f"Killed process PID {pid} with SIG{sig}")
            elif kill_by == "name" and process_name:
                killed = 0
                for proc in psutil.process_iter(['name', 'pid']):
                    try:
                        if process_name.lower() in proc.info['name'].lower():
                            proc.send_signal(getattr(signal, f"SIG{sig}"))
                            killed += 1
                    except (psutil.NoSuchProcess, psutil.AccessDenied):
                        continue
                log(f"Killed {killed} process(es) named {process_name} with SIG{sig}")
            else:
                log("Invalid kill parameters", level="ERROR")
                
        except Exception as e:
            log(f"Error killing process: {str(e)}", level="ERROR")
            
    def ejectVolume(self, action):
        mount_point = str(action.props.get("mountPoint", ""))
        force       = action.props.get("force", False)
        
        try:
            if force:
                cmd = ["diskutil", "unmount", "force", mount_point]
            else:
                cmd = ["diskutil", "unmount", mount_point]
                
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
            
            if result.returncode == 0:
                log(f"Ejected volume: {mount_point}")
            else:
                log(f"Failed to eject volume {mount_point}: {result.stderr}", level="ERROR")
                
        except Exception as e:
            log(f"Error ejecting volume: {str(e)}", level="ERROR")
            
    def mountVolume(self, action):
        volume_path = str(action.props.get("volumePath", ""))
        
        try:
            # Try to mount using diskutil or mount command
            if volume_path.startswith("smb://") or volume_path.startswith("afp://"):
                cmd = ["open", volume_path]
            else:
                cmd = ["diskutil", "mount", volume_path]
                
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
            
            if result.returncode == 0:
                log(f"Mounted volume: {volume_path}")
            else:
                log(f"Failed to mount volume {volume_path}: {result.stderr}", level="ERROR")
                
        except Exception as e:
            log(f"Error mounting volume: {str(e)}", level="ERROR")
            
    def sleepSystem(self, action):
        confirm = action.props.get("confirmSleep", True)
        
        if confirm:
            log("Sleep command received (confirmation required)")
        
        try:
            cmd    = ["pmset", "sleepnow"]
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
            
            if result.returncode == 0:
                log("System sleeping")
            else:
                log(f"Failed to sleep system: {result.stderr}", level="ERROR")
                
        except Exception as e:
            log(f"Error sleeping system: {str(e)}", level="ERROR")
            
    def restartSystem(self, action):
        confirm = action.props.get("confirmRestart", True)
        delay   = int(action.props.get("delaySeconds", "60"))
        
        if confirm:
            log(f"Restart command received (delay: {delay} seconds)")
        
        try:
            cmd    = ["sudo", "shutdown", "-r", f"+{delay//60}"]
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
            
            if result.returncode == 0:
                log(f"System restart scheduled in {delay} seconds")
            else:
                log(f"Failed to restart system: {result.stderr}", level="ERROR")
                
        except Exception as e:
            log(f"Error restarting system: {str(e)}", level="ERROR")
            
    def shutdownSystem(self, action):
        confirm = action.props.get("confirmShutdown", True)
        delay   = int(action.props.get("delaySeconds", "60"))
        
        if confirm:
            log(f"Shutdown command received (delay: {delay} seconds)")
        
        try:
            cmd    = ["sudo", "shutdown", "-h", f"+{delay//60}"]
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
            
            if result.returncode == 0:
                log(f"System shutdown scheduled in {delay} seconds")
            else:
                log(f"Failed to shutdown system: {result.stderr}", level="ERROR")
                
        except Exception as e:
            log(f"Error shutting down system: {str(e)}", level="ERROR")
            
    def runShellCommand(self, action):
        command        = str(action.props.get("command", ""))
        run_as_root    = action.props.get("runAsRoot", False)
        capture_output = action.props.get("captureOutput", True)
        output_var     = str(action.props.get("outputVariable", ""))
        
        try:
            if run_as_root:
                cmd = ["sudo"] + command.split()
            else:
                cmd = command.split()
                
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
            
            log(f"Executed command: {command}")
            
            if capture_output and output_var:
                indigo.variable.updateValue(output_var, result.stdout.strip())
                
            if result.returncode != 0:
                log(f"Command stderr: {result.stderr}", level="WARNING")
                
        except Exception as e:
            log(f"Error running shell command: {str(e)}", level="ERROR")
            
    def setSystemVolume(self, action):
        volume_level = int(action.props.get("volumeLevel", "50"))
        
        try:
            cmd    = ["osascript", "-e", f"set volume output volume {volume_level}"]
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
            
            if result.returncode == 0:
                log(f"Set system volume to {volume_level}%")
            else:
                log(f"Failed to set volume: {result.stderr}", level="ERROR")
                
        except Exception as e:
            log(f"Error setting system volume: {str(e)}", level="ERROR")
            
    def muteSystem(self, action):
        mute_state = str(action.props.get("muteState", "toggle"))
        
        try:
            if mute_state == "mute":
                cmd = ["osascript", "-e", "set volume with output muted"]
            elif mute_state == "unmute":
                cmd = ["osascript", "-e", "set volume without output muted"]
            else:  # toggle
                cmd = ["osascript", "-e", "set volume output muted (not (output muted of (get volume settings)))"]
                
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
            
            if result.returncode == 0:
                log(f"System mute: {mute_state}")
            else:
                log(f"Failed to change mute state: {result.stderr}", level="ERROR")
                
        except Exception as e:
            log(f"Error changing mute state: {str(e)}", level="ERROR")
            
    ########################################
    # HELPER METHODS
    ########################################
    
    def launch_application(self, app_name, app_path="", wait=True):
        try:
            if app_path:
                cmd = ["open", "-a", app_path]
            else:
                cmd = ["open", "-a", app_name]
                
            if wait:
                cmd.append("-W")
                
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
            
            if result.returncode == 0:
                log(f"Launched application: {app_name}")
            else:
                log(f"Failed to launch application {app_name}: {result.stderr}", level="ERROR")
                
        except Exception as e:
            log(f"Error launching application: {str(e)}", level="ERROR")
    
    def quit_application(self, app_name, force=False):
        try:
            if force:
                # Force quit using killall
                cmd = ["killall", app_name]
            else:
                # Graceful quit using osascript
                script = f'tell application "{app_name}" to quit'
                cmd = ["osascript", "-e", script]
                
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
            
            if result.returncode == 0:
                quit_type = "Force quit" if force else "Quit"
                log(f"{quit_type} application: {app_name}")
            else:
                log(f"Failed to quit application {app_name}: {result.stderr}", level="ERROR")
                
        except Exception as e:
            log(f"Error quitting application: {str(e)}", level="ERROR")
    
    def start_caffeinate(self, device):
        try:
            # Check if our tracked process is still running
            if device.id in self.caffeinate_processes:
                process = self.caffeinate_processes[device.id]
                if process.poll() is None:  # Still running
                    log(f"Caffeinate already running (PID: {process.pid})")
                    device.updateStateOnServer('onOffState', True)
                    device.updateStateOnServer('displayStatus', f"Active (PID: {process.pid})")
                    return
                else:
                    # Process died, remove it
                    del self.caffeinate_processes[device.id]
            
            # Build caffeinate command with options
            cmd = ["caffeinate"]
            
            if device.pluginProps.get("preventDisplaySleep", True):
                cmd.append("-d")  # Prevent display sleep
            if device.pluginProps.get("preventSystemSleep", True):
                cmd.append("-i")  # Prevent system sleep
            if device.pluginProps.get("preventDiskSleep", False):
                cmd.append("-m")  # Prevent disk sleep
            
            # Start caffeinate process
            process = subprocess.Popen(cmd)
            self.caffeinate_processes[device.id] = process
            
            device.updateStateOnServer('onOffState', True)
            device.updateStateOnServer('displayStatus', f"Active (PID: {process.pid})")
            log(f"Started caffeinate (PID: {process.pid})")
            
        except Exception as e:
            log(f"Error starting caffeinate: {str(e)}", level="ERROR")
            device.updateStateOnServer('displayStatus', "Error starting")
    
    def stop_caffeinate(self, device):
        try:
            if device.id in self.caffeinate_processes:
                process = self.caffeinate_processes[device.id]
                # Only terminate OUR specific process, not all caffeinate processes
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
                del self.caffeinate_processes[device.id]
                log(f"Stopped caffeinate process (PID: {process.pid})")
            else:
                log(f"No caffeinate process tracked for device {device.name}")
            
            device.updateStateOnServer('onOffState', False)
            device.updateStateOnServer('displayStatus', "Inactive")
            
        except Exception as e:
            log(f"Error stopping caffeinate: {str(e)}", level="ERROR")
            device.updateStateOnServer('displayStatus', "Error stopping")
    
    def update_caffeinate_monitor(self, device):
        """Check if this device's caffeinate process is still running"""
        try:
            caffeinate_running = False
            our_pid = None
            
            # Check if our tracked process is still alive
            if device.id in self.caffeinate_processes:
                process = self.caffeinate_processes[device.id]
                if process.poll() is None:  # Still running
                    caffeinate_running = True
                    our_pid = process.pid
                else:
                    # Our process died unexpectedly
                    log(f"Caffeinate process for {device.name} died unexpectedly", level="WARNING")
                    del self.caffeinate_processes[device.id]
            
            # Update device state based on OUR process only
            if caffeinate_running:
                status = f"Active (PID: {our_pid})"
                device.updateStateOnServer('onOffState', True)
            else:
                status = "Inactive"
                device.updateStateOnServer('onOffState', False)
            
            device.updateStateOnServer('displayStatus', status)
            
        except Exception as e:
            log(f"Error updating caffeinate monitor: {str(e)}", level="ERROR")
    
    def check_external_caffeinate(self):
        """Check for external caffeinate processes and fire trigger if found"""
        try:
            # Get all our managed PIDs
            managed_pids = set()
            for device_id, process in self.caffeinate_processes.items():
                if process.poll() is None:  # Process still running
                    managed_pids.add(process.pid)
            
            # Check for any caffeinate processes not in our managed list
            external_found = False
            external_pids = []
            
            for proc in psutil.process_iter(['name', 'pid']):
                try:
                    if proc.info['name'] == 'caffeinate':
                        pid = proc.info['pid']
                        if pid not in managed_pids:
                            external_found = True
                            external_pids.append(pid)
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    continue
            
            # Fire trigger if external caffeinate detected and we haven't already fired
            if external_found and not self.external_caffeinate_detected:
                log(f"External caffeinate process detected (PIDs: {', '.join(map(str, external_pids))})", level="WARNING")
                # Fire trigger for all matching triggers
                for trigger in indigo.triggers.iter(filter="self.externalCaffeinateDetected"):
                    indigo.trigger.execute(trigger)
                self.external_caffeinate_detected = True
            elif not external_found:
                # Reset flag when no external processes found
                self.external_caffeinate_detected = False
                
        except Exception as e:
            self.debugLog(f"Error checking external caffeinate: {str(e)}")
            
    ########################################
    # MENU CALLBACKS
    ########################################
    
    def toggleDebugging(self):
        if self.debug:
            self.debug = False
            self.pluginPrefs["showDebugInfo"] = False
            indigo.server.log("Debug logging disabled")
        else:
            self.debug = True
            self.pluginPrefs["showDebugInfo"] = True
            indigo.server.log("Debug logging enabled")
        self.savePluginPrefs()
    
    def showPendingTriggers(self):
        if not self.pending_triggers:
            log("No pending delayed triggers")
        else:
            log(f"Pending delayed triggers ({len(self.pending_triggers)}):")
            for trigger_key, pending in self.pending_triggers.items():
                device_id = pending['device_id']
                device = indigo.devices.get(device_id, None)
                device_name = device.name if device else f"Device {device_id}"
                trigger_name = pending['trigger'].name
                fire_time = time.strftime('%H:%M:%S', time.localtime(pending['time']))
                seconds_remaining = int(pending['time'] - time.time())
                log(f"  - '{trigger_name}' for {device_name} (fires at {fire_time}, {seconds_remaining}s remaining)")
    
    ########################################
    # UI METHODS
    ########################################
    
    def getDeviceList(self, filter="", values_dict=None, type_id="", target_id=0):
        """Return list of devices for trigger configuration"""
        device_list = []
        for dev in indigo.devices.iter(filter=filter):
            device_list.append((dev.id, dev.name))
        return device_list
    
    
    ########################################
    # BATTERY MONITOR UPDATE
    ########################################
    
    def update_battery_monitor(self, device):
        try:
            # Get battery info from pmset
            result = subprocess.run(['pmset', '-g', 'batt'], 
                                  capture_output=True, text=True, timeout=5)
            
            charge_percent = 0
            is_charging = False
            time_remaining = "calculating..."
            
            if result.returncode == 0:
                output = result.stdout
                
                # Parse charge percentage
                if '%' in output:
                    try:
                        pct_str = output.split('%')[0].split()[-1]
                        charge_percent = int(pct_str)
                    except (ValueError, IndexError):
                        pass
                
                # Check if charging
                is_charging = 'AC Power' in output or 'charging' in output.lower()
                
                # Parse time remaining
                if '(' in output and ')' in output:
                    time_part = output.split('(')[1].split(')')[0]
                    if 'no estimate' not in time_part and 'calculating' not in time_part:
                        time_remaining = time_part
            
            # Get battery health info from system_profiler
            result2 = subprocess.run(['system_profiler', 'SPPowerDataType'], 
                                    capture_output=True, text=True, timeout=10)
            
            cycle_count = 0
            health = "Unknown"
            max_capacity = 100
            
            if result2.returncode == 0:
                lines = result2.stdout.split('\n')
                for i, line in enumerate(lines):
                    if 'Cycle Count' in line:
                        try:
                            cycle_count = int(line.split(':')[1].strip())
                        except:
                            pass
                    elif 'Condition' in line:
                        health = line.split(':')[1].strip()
                    elif 'Maximum Capacity' in line:
                        try:
                            max_str = line.split(':')[1].strip().replace('%', '')
                            max_capacity = int(max_str)
                        except:
                            pass
            
            # Build display status
            status = f"{charge_percent}% | {'Charging' if is_charging else 'On Battery'} | {time_remaining}"
            
            state_list = [
                {'key': 'chargePercent', 'value': charge_percent},
                {'key': 'isCharging', 'value': is_charging},
                {'key': 'timeRemaining', 'value': time_remaining},
                {'key': 'cycleCount', 'value': cycle_count},
                {'key': 'health', 'value': health},
                {'key': 'maxCapacity', 'value': max_capacity},
                {'key': 'displayStatus', 'value': status}
            ]
            
            device.updateStatesOnServer(state_list)
            
        except Exception as e:
            log(f"Error updating battery monitor: {str(e)}", level="ERROR")
    
    ########################################
    # WIFI MONITOR UPDATE
    ########################################
    
    def update_wifi_monitor(self, device):
        try:
            interface = str(device.pluginProps.get("interface", "en0"))
            
            # Get current SSID
            result = subprocess.run(['networksetup', '-getairportnetwork', interface], 
                                  capture_output=True, text=True, timeout=5)
            
            ssid = ""
            is_connected = False
            signal_strength = 0
            
            if result.returncode == 0:
                output = result.stdout.strip()
                if 'Current Wi-Fi Network:' in output:
                    ssid = output.split('Current Wi-Fi Network:')[1].strip()
                    is_connected = True
                    
                    # Get signal strength using airport command
                    airport_path = '/System/Library/PrivateFrameworks/Apple80211.framework/Versions/Current/Resources/airport'
                    result2 = subprocess.run([airport_path, '-I'], 
                                           capture_output=True, text=True, timeout=5)
                    
                    if result2.returncode == 0:
                        for line in result2.stdout.split('\n'):
                            if 'agrCtlRSSI:' in line:
                                try:
                                    signal_strength = int(line.split(':')[1].strip())
                                except:
                                    pass
            
            # Check for SSID changes and fire trigger
            previous_ssid = self.wifi_ssid_states.get(device.id, None)
            if previous_ssid is not None and previous_ssid != ssid:
                log(f"WiFi network changed from '{previous_ssid}' to '{ssid}'")
                for trigger in indigo.triggers.iter(filter="self.wifiNetworkChanged"):
                    indigo.trigger.execute(trigger)
            
            self.wifi_ssid_states[device.id] = ssid
            
            # Build display status
            if is_connected:
                status = f"{ssid} | {signal_strength} dBm"
            else:
                status = "Not Connected"
            
            state_list = [
                {'key': 'ssid', 'value': ssid},
                {'key': 'isConnected', 'value': is_connected},
                {'key': 'signalStrength', 'value': signal_strength},
                {'key': 'displayStatus', 'value': status}
            ]
            
            device.updateStatesOnServer(state_list)
            
        except Exception as e:
            log(f"Error updating WiFi monitor: {str(e)}", level="ERROR")
    
    ########################################
    # POWER ADAPTER MONITOR UPDATE
    ########################################
    
    def update_power_adapter_monitor(self, device):
        try:
            # Get power source info
            result = subprocess.run(['pmset', '-g', 'batt'], 
                                  capture_output=True, text=True, timeout=5)
            
            on_ac_power = False
            wattage = 0
            
            if result.returncode == 0:
                output = result.stdout
                on_ac_power = 'AC Power' in output
                
                # Try to get wattage from system_profiler
                result2 = subprocess.run(['system_profiler', 'SPPowerDataType'], 
                                       capture_output=True, text=True, timeout=10)
                
                if result2.returncode == 0:
                    lines = result2.stdout.split('\n')
                    for line in lines:
                        if 'Wattage' in line or 'Power' in line:
                            try:
                                watt_str = line.split(':')[1].strip().split()[0]
                                wattage = int(watt_str.replace('W', ''))
                            except:
                                pass
            
            # Check for power adapter changes and fire triggers
            previous_state = self.power_adapter_states.get(device.id, None)
            if previous_state is not None and previous_state != on_ac_power:
                if on_ac_power:
                    log("Power adapter connected")
                    for trigger in indigo.triggers.iter(filter="self.powerAdapterConnected"):
                        indigo.trigger.execute(trigger)
                else:
                    log("Power adapter disconnected")
                    for trigger in indigo.triggers.iter(filter="self.powerAdapterDisconnected"):
                        indigo.trigger.execute(trigger)
            
            self.power_adapter_states[device.id] = on_ac_power
            
            # Build display status
            if on_ac_power:
                status = f"AC Power | {wattage}W" if wattage > 0 else "AC Power"
            else:
                status = "Battery Power"
            
            state_list = [
                {'key': 'onACPower', 'value': on_ac_power},
                {'key': 'wattage', 'value': wattage},
                {'key': 'displayStatus', 'value': status}
            ]
            
            device.updateStatesOnServer(state_list)
            
        except Exception as e:
            log(f"Error updating power adapter monitor: {str(e)}", level="ERROR")
    
    ########################################
    # VPN MONITOR UPDATE
    ########################################
    
    def update_vpn_monitor(self, device):
        try:
            vpn_name = str(device.pluginProps.get("vpnName", ""))
            
            if not vpn_name:
                device.updateStateOnServer('displayStatus', "No VPN name configured")
                return
            
            # Check VPN status using scutil
            result = subprocess.run(['scutil', '--nc', 'status', vpn_name], 
                                  capture_output=True, text=True, timeout=5)
            
            is_connected = False
            
            if result.returncode == 0:
                output = result.stdout.lower()
                is_connected = 'connected' in output and 'disconnected' not in output
            
            # Check for VPN connection changes and fire triggers
            previous_state = self.vpn_connected_states.get(device.id, None)
            if previous_state is not None and previous_state != is_connected:
                if is_connected:
                    log(f"VPN '{vpn_name}' connected")
                    for trigger in indigo.triggers.iter(filter="self.vpnConnected"):
                        indigo.trigger.execute(trigger)
                else:
                    log(f"VPN '{vpn_name}' disconnected")
                    for trigger in indigo.triggers.iter(filter="self.vpnDisconnected"):
                        indigo.trigger.execute(trigger)
            
            self.vpn_connected_states[device.id] = is_connected
            
            # Build display status
            status = f"{vpn_name}: {'Connected' if is_connected else 'Disconnected'}"
            
            state_list = [
                {'key': 'isConnected', 'value': is_connected},
                {'key': 'displayStatus', 'value': status}
            ]
            
            device.updateStatesOnServer(state_list)
            
        except Exception as e:
            log(f"Error updating VPN monitor: {str(e)}", level="ERROR")
    
    ########################################
    # INTERNET CONNECTIVITY MONITOR UPDATE
    ########################################
    
    def _fire_delayed_or_immediate(self, device, trigger, pending_type, delay_minutes, repeat_minutes):
        """Helper: schedule a delayed trigger or fire immediately, matching the pattern
        used for interfaceDown / applicationStopped / processStopped."""
        if delay_minutes > 0:
            trigger_key = f"{pending_type}_{device.id}_{trigger.id}"
            if trigger_key not in self.pending_triggers:
                self.pending_triggers[trigger_key] = {
                    'time':      time.time() + (delay_minutes * 60),
                    'device_id': device.id,
                    'type':      pending_type,
                    'trigger':   trigger,
                }
                log(f"Scheduled delayed trigger '{trigger.name}' in {delay_minutes} minute(s)")
        else:
            indigo.trigger.execute(trigger)
            repeat = repeat_minutes
            if repeat > 0:
                trigger_key = f"{pending_type}_{device.id}_{trigger.id}"
                self.pending_triggers[trigger_key] = {
                    'time':      time.time() + (repeat * 60),
                    'device_id': device.id,
                    'type':      pending_type,
                    'trigger':   trigger,
                }
    
    def _get_lan_addresses(self):
        """Return (primary_interface, lan_ipv4, lan_ipv6, gateway_ipv4) using only stdlib."""
        primary_iface = ""
        lan_ipv4      = ""
        lan_ipv6      = ""
        gateway_ipv4  = ""
        
        # Determine the interface with the default IPv4 route.
        # On macOS `route` lives at /sbin/route; use the absolute path because the
        # plugin host's PATH may not include /sbin.
        route_bin = "/sbin/route"
        if not os.path.exists(route_bin):
            route_bin = "route"  # fallback to PATH lookup
        try:
            r = subprocess.run([route_bin, '-n', 'get', 'default'],
                               capture_output=True, text=True, timeout=5)
            if r.returncode == 0:
                for line in r.stdout.splitlines():
                    line = line.strip()
                    if line.startswith('interface:'):
                        primary_iface = line.split(':', 1)[1].strip()
                    elif line.startswith('gateway:'):
                        gateway_ipv4 = line.split(':', 1)[1].strip()
            else:
                self.debugLog(f"route returned rc={r.returncode}: "
                              f"stderr={r.stderr.strip()[:200]}")
        except FileNotFoundError:
            self.debugLog(f"route binary not found at {route_bin}")
        except Exception as e:
            self.debugLog(f"route lookup error: {e}")
        
        # Get addresses on the primary interface using psutil (already a dependency)
        if primary_iface:
            try:
                addrs = psutil.net_if_addrs().get(primary_iface, [])
                for a in addrs:
                    fam_name = a.family.name if hasattr(a.family, 'name') else str(a.family)
                    if fam_name in ('AF_INET',) and not lan_ipv4:
                        lan_ipv4 = a.address
                    elif fam_name in ('AF_INET6',):
                        # Prefer a non-link-local global address
                        addr = a.address.split('%', 1)[0]
                        if not addr.lower().startswith('fe80') and not lan_ipv6:
                            lan_ipv6 = addr
            except Exception as e:
                self.debugLog(f"psutil net_if_addrs error: {e}")
        
        # Fall back to a UDP-socket trick for IPv4 if nothing found
        if not lan_ipv4:
            try:
                s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                s.settimeout(1)
                s.connect(('1.1.1.1', 80))
                lan_ipv4 = s.getsockname()[0]
                s.close()
            except Exception:
                pass
        
        return primary_iface, lan_ipv4, lan_ipv6, gateway_ipv4
    
    def _ping_host(self, host, count, timeout_seconds):
        """Run a ping and return (success, latency_ms, packet_loss_pct).
        Uses macOS ping syntax: -c count, -W per-packet timeout in MILLISECONDS.
        Note: on macOS, -t is a total deadline in SECONDS but we deliberately omit
        it -- ping naturally exits after -c packets, and -t can kill the process
        before the summary line is printed which trashes our parse.
        """
        ping_bin = "/sbin/ping"
        if not os.path.exists(ping_bin):
            ping_bin = "ping"  # fallback to PATH lookup
        
        # Per-packet timeout in ms; the whole run can take up to
        # (count - 1) seconds of inter-packet gaps + count * timeout for replies.
        per_packet_ms  = max(int(timeout_seconds * 1000), 500)
        subprocess_timeout = (count * timeout_seconds) + count + 3
        
        try:
            r = subprocess.run(
                [ping_bin, '-c', str(count), '-W', str(per_packet_ms), host],
                capture_output=True, text=True, timeout=subprocess_timeout
            )
            output = r.stdout or ""
            
            # When ping completely fails to start (e.g. permission, no route) we
            # often see meaningful info on stderr -- log it in debug mode.
            if r.returncode != 0 and r.stderr:
                self.debugLog(f"ping {host} rc={r.returncode} stderr: "
                              f"{r.stderr.strip()[:200]}")
            if self.debug and output:
                # Trim to last 300 chars to keep logs tidy
                self.debugLog(f"ping {host} stdout tail: "
                              f"{output[-300:].replace(chr(10), ' | ')}")
            
            # Packet loss line: "3 packets transmitted, 3 packets received, 0.0% packet loss"
            loss_pct = 100.0
            m = re.search(r'([\d.]+)%\s*packet loss', output)
            if m:
                try:
                    loss_pct = float(m.group(1))
                except ValueError:
                    pass
            
            # Average latency: macOS uses "round-trip", Linux uses "rtt"
            avg_ms = 0.0
            m = re.search(r'(?:round-trip|rtt)[^=]*=\s*[\d.]+/([\d.]+)/', output)
            if m:
                try:
                    avg_ms = float(m.group(1))
                except ValueError:
                    pass
            
            # ping exits 0 if it got any reply, 2 if no reply, other on error.
            # Trust packet loss < 100 as the source of truth -- some macOS ping
            # builds return non-zero even with partial success in unusual cases.
            success = loss_pct < 100.0
            return success, round(avg_ms, 1), round(loss_pct, 1)
        except subprocess.TimeoutExpired:
            self.debugLog(f"ping {host} subprocess timed out after "
                          f"{subprocess_timeout}s")
            return False, 0.0, 100.0
        except FileNotFoundError:
            log(f"ping binary not found at {ping_bin}", level="ERROR")
            return False, 0.0, 100.0
        except Exception as e:
            self.debugLog(f"_ping_host error for {host}: {e}")
            return False, 0.0, 100.0
    
    def _lookup_wan_ipv4(self, method, timeout=5):
        """Look up WAN IPv4. Returns string or empty on failure."""
        try:
            if method == "ipify":
                req = urllib.request.Request("https://api.ipify.org",
                                             headers={'User-Agent': 'MacManager-Indigo'})
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    return resp.read().decode('utf-8').strip()
            elif method == "icanhazip":
                req = urllib.request.Request("https://ipv4.icanhazip.com",
                                             headers={'User-Agent': 'MacManager-Indigo'})
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    return resp.read().decode('utf-8').strip()
            elif method == "opendns":
                r = subprocess.run(
                    ['dig', '+short', 'myip.opendns.com', '@resolver1.opendns.com'],
                    capture_output=True, text=True, timeout=timeout
                )
                if r.returncode == 0:
                    return r.stdout.strip().splitlines()[0] if r.stdout.strip() else ""
        except Exception as e:
            self.debugLog(f"WAN IPv4 lookup failed ({method}): {e}")
        return ""
    
    def _lookup_wan_ipv6(self, method, timeout=5):
        """Look up WAN IPv6. Returns string or empty on failure."""
        try:
            if method == "ipify":
                req = urllib.request.Request("https://api6.ipify.org",
                                             headers={'User-Agent': 'MacManager-Indigo'})
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    return resp.read().decode('utf-8').strip()
            elif method == "icanhazip":
                req = urllib.request.Request("https://ipv6.icanhazip.com",
                                             headers={'User-Agent': 'MacManager-Indigo'})
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    return resp.read().decode('utf-8').strip()
            elif method == "opendns":
                r = subprocess.run(
                    ['dig', '+short', '-6', 'AAAA', 'myip.opendns.com',
                     '@resolver1.ipv6-sandbox.opendns.com'],
                    capture_output=True, text=True, timeout=timeout
                )
                if r.returncode == 0:
                    return r.stdout.strip().splitlines()[0] if r.stdout.strip() else ""
        except Exception as e:
            self.debugLog(f"WAN IPv6 lookup failed ({method}): {e}")
        return ""
    
    def _ipv6_prefix64(self, addr):
        """Return the /64 prefix of an IPv6 address as a normalised string.
        Used to detect "real" WAN IPv6 changes while ignoring privacy-extension
        rotation of the host portion (macOS rotates this every few hours)."""
        if not addr:
            return ""
        try:
            # Strip any zone id (e.g. fe80::1%en0)
            clean = addr.split('%', 1)[0]
            # Use ipaddress.IPv6Interface with a /64 to extract the network half
            import ipaddress
            net = ipaddress.IPv6Interface(f"{clean}/64").network
            # network.network_address gives us the zeroed /64 — return as compressed string
            return str(net.network_address)
        except Exception:
            # Fallback: take the first four colon-separated groups
            try:
                groups = addr.split('%', 1)[0].split(':')
                if len(groups) >= 4:
                    return ":".join(groups[:4])
            except Exception:
                pass
            return addr
    
    def update_internet_monitor(self, device):
        try:
            props          = device.pluginProps
            targets_raw    = str(props.get("pingTargets", "1.1.1.1, 8.8.8.8, 9.9.9.9"))
            targets        = [t.strip() for t in targets_raw.split(',') if t.strip()]
            try:
                count = max(1, int(props.get("pingCount", "3")))
            except (TypeError, ValueError):
                count = 3
            try:
                ping_timeout = max(1, int(props.get("pingTimeoutSeconds", "3")))
            except (TypeError, ValueError):
                ping_timeout = 3
            try:
                failure_threshold = max(1, int(props.get("failureThreshold", "2")))
            except (TypeError, ValueError):
                failure_threshold = 2
            wan_method     = str(props.get("wanLookupMethod", "ipify"))
            check_ipv6     = bool(props.get("checkIPv6", True))
            try:
                wan_refresh_every = max(1, int(props.get("wanRefreshEvery", "10")))
            except (TypeError, ValueError):
                wan_refresh_every = 10
            target_logic = str(props.get("targetLogic", "any")).lower()
            if target_logic not in ("any", "all"):
                target_logic = "any"
            
            # --- Ping phase ------------------------------------------------
            # ANY mode: first responder wins, stop at first success.
            # ALL mode: every target must respond, "responding_target" becomes
            #           a summary string of all hits.
            responding_target = ""
            latency_ms        = 0.0
            loss_pct          = 100.0
            
            if target_logic == "all":
                latencies   = []
                losses      = []
                responders  = []
                all_passed  = True
                for target in targets:
                    ok, lat, loss = self._ping_host(target, count, ping_timeout)
                    if ok:
                        responders.append(target)
                        latencies.append(lat)
                        losses.append(loss)
                    else:
                        all_passed = False
                        # Don't break — still test the rest so the log/debug
                        # info is complete. The early-exit optimisation isn't
                        # worth the user-confusion of partial results.
                if all_passed and targets:
                    responding_target = f"all {len(targets)} targets"
                    latency_ms        = round(max(latencies), 1) if latencies else 0.0
                    loss_pct          = round(sum(losses) / len(losses), 1) if losses else 0.0
                else:
                    # Surface which one(s) failed at debug level
                    failed = [t for t in targets if t not in responders]
                    if failed:
                        self.debugLog(f"ALL-mode: failed targets {failed}")
            else:
                for target in targets:
                    ok, lat, loss = self._ping_host(target, count, ping_timeout)
                    if ok:
                        responding_target = target
                        latency_ms        = lat
                        loss_pct          = loss
                        break
            
            raw_online = bool(responding_target)
            
            # Failure debouncing
            prev_failures = device.states.get('consecutiveFailures', 0) or 0
            if raw_online:
                consecutive_failures = 0
            else:
                consecutive_failures = prev_failures + 1
            
            is_online = raw_online or (consecutive_failures < failure_threshold)
            
            # --- LAN address phase ----------------------------------------
            primary_iface, lan_ipv4, lan_ipv6, gateway_ipv4 = self._get_lan_addresses()
            
            # --- WAN address phase (throttled) ----------------------------
            counter   = self.wan_update_counters.get(device.id, wan_refresh_every)  # force first run
            wan_ipv4  = device.states.get('wanIPv4', '') or ''
            wan_ipv6  = device.states.get('wanIPv6', '') or ''
            
            if is_online and wan_method != "disabled" and counter >= wan_refresh_every:
                new_v4 = self._lookup_wan_ipv4(wan_method)
                if new_v4:
                    wan_ipv4 = new_v4
                if check_ipv6:
                    new_v6 = self._lookup_wan_ipv6(wan_method)
                    if new_v6:
                        wan_ipv6 = new_v6
                self.wan_update_counters[device.id] = 0
            else:
                self.wan_update_counters[device.id] = counter + 1
            
            # If we're offline, blank the WAN addresses so they don't look stale
            if not is_online:
                wan_ipv4 = ""
                wan_ipv6 = ""
            
            # --- Trigger handling -----------------------------------------
            previous_online = self.internet_online_states.get(device.id, None)
            last_change_time = device.states.get('lastChangeTime', '') or ''
            
            if previous_online is not None and previous_online != is_online:
                last_change_time = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
                if is_online:
                    log(f"Internet is back online (via {responding_target}, {latency_ms} ms)")
                    for trigger in indigo.triggers.iter(filter="self.internetOnline"):
                        try:
                            sel_device_id = int(trigger.pluginProps.get("internetDevice", 0))
                        except (TypeError, ValueError):
                            sel_device_id = 0
                        if sel_device_id == device.id:
                            indigo.trigger.execute(trigger)
                    # Cancel any pending internet_offline delayed triggers for this device
                    for tkey in list(self.pending_triggers.keys()):
                        if tkey.startswith(f"internet_offline_{device.id}_"):
                            del self.pending_triggers[tkey]
                else:
                    log("Internet appears to be offline")
                    for trigger in indigo.triggers.iter(filter="self.internetOffline"):
                        try:
                            sel_device_id = int(trigger.pluginProps.get("internetDevice", 0))
                        except (TypeError, ValueError):
                            sel_device_id = 0
                        if sel_device_id != device.id:
                            continue
                        try:
                            delay = int(trigger.pluginProps.get("delayMinutes", "0"))
                        except (TypeError, ValueError):
                            delay = 0
                        try:
                            repeat = int(trigger.pluginProps.get("repeatMinutes", "0"))
                        except (TypeError, ValueError):
                            repeat = 0
                        self._fire_delayed_or_immediate(device, trigger, 'internet_offline',
                                                       delay, repeat)
            
            self.internet_online_states[device.id] = is_online
            
            # WAN IP changed trigger
            # macOS rotates IPv6 host bits every few hours (privacy extensions),
            # so by default we compare just the /64 prefix - that's what your ISP
            # actually assigns and what users want to know about. Full-address
            # comparison is available for those who specifically want it.
            ipv6_compare_mode = str(props.get("ipv6CompareMode", "prefix")).lower()
            
            prev_wan_v4 = self.wan_ipv4_states.get(device.id, None)
            prev_wan_v6 = self.wan_ipv6_states.get(device.id, None)
            
            v4_changed = (prev_wan_v4 is not None and prev_wan_v4 != wan_ipv4
                          and wan_ipv4 and prev_wan_v4)
            
            if ipv6_compare_mode == "prefix":
                v6_changed = (prev_wan_v6 is not None
                              and self._ipv6_prefix64(prev_wan_v6)
                                  != self._ipv6_prefix64(wan_ipv6)
                              and wan_ipv6 and prev_wan_v6)
            else:
                v6_changed = (prev_wan_v6 is not None and prev_wan_v6 != wan_ipv6
                              and wan_ipv6 and prev_wan_v6)
            
            if v4_changed or v6_changed:
                changed_family = "ipv4" if v4_changed and not v6_changed else \
                                 ("ipv6" if v6_changed and not v4_changed else "any")
                # Only log the family/families that actually changed.
                change_bits = []
                if v4_changed:
                    change_bits.append(f"v4 {prev_wan_v4} -> {wan_ipv4}")
                if v6_changed:
                    if ipv6_compare_mode == "prefix":
                        change_bits.append(
                            f"v6 prefix {self._ipv6_prefix64(prev_wan_v6)}::/64 -> "
                            f"{self._ipv6_prefix64(wan_ipv6)}::/64")
                    else:
                        change_bits.append(f"v6 {prev_wan_v6} -> {wan_ipv6}")
                log(f"WAN IP changed ({', '.join(change_bits)})")
                
                for trigger in indigo.triggers.iter(filter="self.wanIPChanged"):
                    try:
                        sel_device_id = int(trigger.pluginProps.get("internetDevice", 0))
                    except (TypeError, ValueError):
                        sel_device_id = 0
                    if sel_device_id != device.id:
                        continue
                    fam = str(trigger.pluginProps.get("ipFamily", "any"))
                    if fam == "any" or fam == changed_family or \
                       (fam == "ipv4" and v4_changed) or (fam == "ipv6" and v6_changed):
                        indigo.trigger.execute(trigger)
            
            self.wan_ipv4_states[device.id] = wan_ipv4
            self.wan_ipv6_states[device.id] = wan_ipv6
            
            # --- Display + state push -------------------------------------
            if is_online:
                bits = ["Online"]
                if responding_target:
                    bits.append(f"{responding_target} {latency_ms} ms")
                if wan_ipv4:
                    bits.append(f"WAN {wan_ipv4}")
                status = " | ".join(bits)
            else:
                status = f"Offline ({consecutive_failures} failures)"
            
            state_list = [
                {'key': 'onOffState',          'value': is_online},
                {'key': 'isOnline',            'value': is_online},
                {'key': 'latencyMs',           'value': latency_ms},
                {'key': 'packetLossPercent',   'value': loss_pct},
                {'key': 'respondingTarget',    'value': responding_target},
                {'key': 'consecutiveFailures', 'value': consecutive_failures},
                {'key': 'wanIPv4',             'value': wan_ipv4},
                {'key': 'wanIPv6',             'value': wan_ipv6},
                {'key': 'lanIPv4',             'value': lan_ipv4},
                {'key': 'lanIPv6',             'value': lan_ipv6},
                {'key': 'primaryInterface',    'value': primary_iface},
                {'key': 'gatewayIPv4',         'value': gateway_ipv4},
                {'key': 'lastChangeTime',      'value': last_change_time},
                {'key': 'displayStatus',       'value': status},
            ]
            device.updateStatesOnServer(state_list)
            
            # Reflect on/off in the UI image
            try:
                if is_online:
                    device.updateStateImageOnServer(indigo.kStateImageSel.SensorOn)
                else:
                    device.updateStateImageOnServer(indigo.kStateImageSel.SensorTripped)
            except Exception:
                pass
            
        except Exception as e:
            log(f"Error updating internet monitor: {str(e)}", level="ERROR")
    
    ########################################
    # PORT/SERVICE REACHABILITY UPDATE
    ########################################
    
    def update_port_monitor(self, device):
        try:
            props   = device.pluginProps
            host    = str(props.get("targetHost", "")).strip()
            port_s  = str(props.get("targetPort", "")).strip()
            try:
                timeout_s = max(1, int(props.get("connectTimeoutSeconds", "3")))
            except (TypeError, ValueError):
                timeout_s = 3
            try:
                failure_threshold = max(1, int(props.get("failureThreshold", "2")))
            except (TypeError, ValueError):
                failure_threshold = 2
            
            if not host or not port_s:
                device.updateStateOnServer('displayStatus', "Host and port required")
                return
            try:
                port = int(port_s)
            except ValueError:
                device.updateStateOnServer('displayStatus', f"Invalid port: {port_s}")
                return
            
            resolved_address = ""
            last_error       = ""
            response_time_ms = 0.0
            raw_reachable    = False
            
            try:
                # Resolve once (prefers IPv4 then IPv6 via getaddrinfo's natural order)
                infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
                if infos:
                    family, socktype, proto, _, sockaddr = infos[0]
                    resolved_address = sockaddr[0]
                    
                    start = time.time()
                    s = socket.socket(family, socktype, proto)
                    s.settimeout(timeout_s)
                    try:
                        s.connect(sockaddr)
                        response_time_ms = round((time.time() - start) * 1000.0, 1)
                        raw_reachable    = True
                    finally:
                        s.close()
            except socket.gaierror as e:
                last_error = f"DNS: {e}"
            except (socket.timeout, TimeoutError):
                last_error = "Connection timed out"
            except OSError as e:
                last_error = f"{e}"
            except Exception as e:
                last_error = f"{e}"
            
            # Failure debouncing
            prev_failures = device.states.get('consecutiveFailures', 0) or 0
            if raw_reachable:
                consecutive_failures = 0
            else:
                consecutive_failures = prev_failures + 1
            
            is_reachable = raw_reachable or (consecutive_failures < failure_threshold)
            
            # Trigger handling
            previous = self.port_reachable_states.get(device.id, None)
            last_change_time = device.states.get('lastChangeTime', '') or ''
            
            if previous is not None and previous != is_reachable:
                last_change_time = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
                if is_reachable:
                    log(f"Port reachable: {host}:{port} ({response_time_ms} ms)")
                    for trigger in indigo.triggers.iter(filter="self.portReachable"):
                        try:
                            sel_id = int(trigger.pluginProps.get("portDevice", 0))
                        except (TypeError, ValueError):
                            sel_id = 0
                        if sel_id == device.id:
                            indigo.trigger.execute(trigger)
                    for tkey in list(self.pending_triggers.keys()):
                        if tkey.startswith(f"port_unreachable_{device.id}_"):
                            del self.pending_triggers[tkey]
                else:
                    log(f"Port unreachable: {host}:{port} ({last_error})")
                    for trigger in indigo.triggers.iter(filter="self.portUnreachable"):
                        try:
                            sel_id = int(trigger.pluginProps.get("portDevice", 0))
                        except (TypeError, ValueError):
                            sel_id = 0
                        if sel_id != device.id:
                            continue
                        try:
                            delay = int(trigger.pluginProps.get("delayMinutes", "0"))
                        except (TypeError, ValueError):
                            delay = 0
                        try:
                            repeat = int(trigger.pluginProps.get("repeatMinutes", "0"))
                        except (TypeError, ValueError):
                            repeat = 0
                        self._fire_delayed_or_immediate(device, trigger, 'port_unreachable',
                                                       delay, repeat)
            
            self.port_reachable_states[device.id] = is_reachable
            
            if is_reachable:
                status = f"{host}:{port} OK ({response_time_ms} ms)"
            else:
                status = f"{host}:{port} DOWN" + (f" - {last_error}" if last_error else "")
            
            state_list = [
                {'key': 'onOffState',          'value': is_reachable},
                {'key': 'isReachable',         'value': is_reachable},
                {'key': 'responseTimeMs',      'value': response_time_ms},
                {'key': 'resolvedAddress',     'value': resolved_address},
                {'key': 'lastError',           'value': last_error},
                {'key': 'consecutiveFailures', 'value': consecutive_failures},
                {'key': 'lastChangeTime',      'value': last_change_time},
                {'key': 'displayStatus',       'value': status},
            ]
            device.updateStatesOnServer(state_list)
            
            try:
                if is_reachable:
                    device.updateStateImageOnServer(indigo.kStateImageSel.SensorOn)
                else:
                    device.updateStateImageOnServer(indigo.kStateImageSel.SensorTripped)
            except Exception:
                pass
            
        except Exception as e:
            log(f"Error updating port monitor: {str(e)}", level="ERROR")
    
    ########################################
    # TIME MACHINE BACKUP MONITOR UPDATE
    ########################################
    
    def _tm_parse_status(self):
        """Parse `tmutil status` plist output. Returns dict with keys:
        Running (bool), Phase (str), Percent (float 0-100)."""
        info = {'Running': False, 'Phase': '', 'Percent': 0.0}
        try:
            r = subprocess.run(['tmutil', 'status'],
                               capture_output=True, text=True, timeout=10)
            if r.returncode != 0:
                return info
            output = r.stdout
            # tmutil status returns a plist-like dict. Try parsing as XML plist first.
            # When `tmutil status` runs from CLI it returns a plist, but the dict
            # is preceded by "Backup session status:". Strip non-plist prefix.
            idx = output.find('{')
            if idx < 0:
                return info
            body = output[idx:]
            # Simple regex parse (tmutil status output is not strict plist XML)
            m_running = re.search(r'Running\s*=\s*(\d+)', body)
            if m_running:
                info['Running'] = m_running.group(1) == "1"
            m_phase = re.search(r'BackupPhase\s*=\s*"?([^;"\n]+)"?\s*;', body)
            if m_phase:
                info['Phase'] = m_phase.group(1).strip()
            m_pct = re.search(r'Percent\s*=\s*"?([\d.]+)"?\s*;', body)
            if m_pct:
                try:
                    info['Percent'] = round(float(m_pct.group(1)) * 100.0, 1)
                except ValueError:
                    pass
        except Exception as e:
            self.debugLog(f"_tm_parse_status error: {e}")
        return info
    
    def _tm_latest_backup(self):
        """Return (latest_timestamp_str, hours_since_latest_float) or ("", -1)."""
        try:
            r = subprocess.run(['tmutil', 'latestbackup'],
                               capture_output=True, text=True, timeout=10)
            path = r.stdout.strip() if r.returncode == 0 else ""
            if not path:
                return "", -1.0
            # Snapshot folder names are dates like "2026-05-13-141022.backup" or
            # for APFS snapshots they may be different; fall back to mtime.
            ts = None
            base = os.path.basename(path.rstrip('/'))
            m = re.match(r'(\d{4}-\d{2}-\d{2}-\d{6})', base)
            if m:
                try:
                    ts = datetime.strptime(m.group(1), '%Y-%m-%d-%H%M%S')
                except ValueError:
                    ts = None
            if ts is None:
                try:
                    ts = datetime.fromtimestamp(os.path.getmtime(path))
                except Exception:
                    pass
            if ts is None:
                return "", -1.0
            hours = (datetime.now() - ts).total_seconds() / 3600.0
            return ts.strftime('%Y-%m-%d %H:%M:%S'), round(hours, 2)
        except Exception as e:
            self.debugLog(f"_tm_latest_backup error: {e}")
            return "", -1.0
    
    def _tm_destination(self):
        """Return (destination_name, available_bool)."""
        try:
            r = subprocess.run(['tmutil', 'destinationinfo'],
                               capture_output=True, text=True, timeout=10)
            if r.returncode != 0:
                return "", False
            name      = ""
            mount_pt  = ""
            url       = ""
            for line in r.stdout.splitlines():
                s = line.strip()
                if s.startswith("Name"):
                    name = s.split(':', 1)[-1].strip()
                elif s.startswith("Mount Point"):
                    mount_pt = s.split(':', 1)[-1].strip()
                elif s.startswith("URL"):
                    url = s.split(':', 1)[-1].strip()
            available = False
            if mount_pt:
                available = os.path.ismount(mount_pt) or os.path.isdir(mount_pt)
            elif url:
                # Network destination - mark available if any mount point under /Volumes carries the name
                available = name and any(name.lower() in v.lower()
                                         for v in os.listdir('/Volumes') if os.path.isdir('/Volumes'))
            return name, bool(available)
        except Exception as e:
            self.debugLog(f"_tm_destination error: {e}")
            return "", False
    
    def _tm_is_enabled(self):
        try:
            r = subprocess.run(['defaults', 'read',
                                '/Library/Preferences/com.apple.TimeMachine.plist',
                                'AutoBackup'],
                               capture_output=True, text=True, timeout=5)
            if r.returncode == 0:
                return r.stdout.strip() == "1"
        except Exception:
            pass
        return False
    
    def update_time_machine_monitor(self, device):
        try:
            try:
                stale_hours = max(1, int(device.pluginProps.get("staleHours", "48")))
            except (TypeError, ValueError):
                stale_hours = 48
            
            is_enabled = self._tm_is_enabled()
            status     = self._tm_parse_status()
            is_running = status['Running']
            phase      = status['Phase']
            pct        = status['Percent']
            
            last_str, hours_since = self._tm_latest_backup()
            dest_name, dest_avail = self._tm_destination()
            
            if hours_since < 0:
                is_stale = is_enabled  # no backup ever, count as stale only if TM is enabled
                hours_value = 0.0
            else:
                is_stale = hours_since >= stale_hours
                hours_value = hours_since
            
            # Triggers
            prev_running = self.tm_running_states.get(device.id, None)
            if prev_running is not None and prev_running != is_running:
                if is_running:
                    log("Time Machine backup started")
                    for trigger in indigo.triggers.iter(filter="self.timeMachineStarted"):
                        try:
                            sel = int(trigger.pluginProps.get("tmDevice", 0))
                        except (TypeError, ValueError):
                            sel = 0
                        if sel == device.id:
                            indigo.trigger.execute(trigger)
                else:
                    log("Time Machine backup finished")
                    for trigger in indigo.triggers.iter(filter="self.timeMachineFinished"):
                        try:
                            sel = int(trigger.pluginProps.get("tmDevice", 0))
                        except (TypeError, ValueError):
                            sel = 0
                        if sel == device.id:
                            indigo.trigger.execute(trigger)
            self.tm_running_states[device.id] = is_running
            
            prev_stale = self.tm_stale_states.get(device.id, None)
            if prev_stale is False and is_stale:
                log(f"Time Machine backup is stale ({hours_value:.1f} hours since last)")
                for trigger in indigo.triggers.iter(filter="self.timeMachineStale"):
                    try:
                        sel = int(trigger.pluginProps.get("tmDevice", 0))
                    except (TypeError, ValueError):
                        sel = 0
                    if sel == device.id:
                        indigo.trigger.execute(trigger)
            self.tm_stale_states[device.id] = is_stale
            
            # Display
            if not is_enabled:
                status_str = "Time Machine disabled"
            elif is_running:
                status_str = f"Backing up ({pct:.0f}% - {phase})" if phase else f"Backing up ({pct:.0f}%)"
            elif last_str:
                age_str = f"{hours_value:.1f}h ago"
                status_str = f"Last: {age_str}" + (" (STALE)" if is_stale else "")
            else:
                status_str = "No backup found"
            
            state_list = [
                {'key': 'isEnabled',            'value': is_enabled},
                {'key': 'isRunning',            'value': is_running},
                {'key': 'lastBackupTime',       'value': last_str},
                {'key': 'hoursSinceLastBackup', 'value': hours_value},
                {'key': 'isStale',              'value': is_stale},
                {'key': 'destination',          'value': dest_name},
                {'key': 'destinationAvailable', 'value': dest_avail},
                {'key': 'phase',                'value': phase},
                {'key': 'percentComplete',      'value': pct},
                {'key': 'displayStatus',        'value': status_str},
            ]
            device.updateStatesOnServer(state_list)
            
        except Exception as e:
            log(f"Error updating Time Machine monitor: {str(e)}", level="ERROR")
    
    ########################################
    # THERMAL PRESSURE MONITOR UPDATE
    ########################################
    
    # Pressure levels ordered from least to most severe. Used for "at-or-above"
    # threshold comparison against the user's configured warning level.
    _THERMAL_PRESSURE_LEVELS = ['Nominal', 'Moderate', 'Heavy', 'Trapping']
    
    def _read_thermal_pressure(self):
        """Read thermal pressure from `pmset -g therm`. No root required.
        Returns (pressure_level_str, cpu_speed_limit_int) where pressure_level_str
        is one of Nominal/Moderate/Heavy/Trapping/'' and cpu_speed_limit_int is
        0-100 (or -1 if unavailable)."""
        try:
            r = subprocess.run(['/usr/bin/pmset', '-g', 'therm'],
                               capture_output=True, text=True, timeout=5)
            if r.returncode != 0:
                # Fall back to PATH-based lookup if absolute path doesn't exist
                r = subprocess.run(['pmset', '-g', 'therm'],
                                   capture_output=True, text=True, timeout=5)
                if r.returncode != 0:
                    self.debugLog(f"pmset rc={r.returncode}: "
                                  f"{r.stderr.strip()[:200]}")
                    return '', -1
            
            # Output looks like:
            #   Note: No thermal warning level has been recorded
            # or:
            #   CPU_Scheduler_Limit  = 100
            #   CPU_Speed_Limit      = 100
            #   CPU_Available_CPUs   = 8
            m = re.search(r'CPU_Speed_Limit\s*=\s*(\d+)', r.stdout)
            if m:
                try:
                    val = int(m.group(1))
                    if val >= 100:
                        return 'Nominal', val
                    elif val >= 75:
                        return 'Moderate', val
                    elif val >= 50:
                        return 'Heavy', val
                    else:
                        return 'Trapping', val
                except ValueError:
                    pass
            
            # If pmset reports "No thermal warning level has been recorded" we
            # can safely assume Nominal -- the kernel reports nothing when
            # there's no thermal pressure to report.
            if 'No thermal warning' in r.stdout or not r.stdout.strip():
                return 'Nominal', 100
            
        except FileNotFoundError:
            self.debugLog("pmset binary not found")
        except subprocess.TimeoutExpired:
            self.debugLog("pmset timed out")
        except Exception as e:
            self.debugLog(f"_read_thermal_pressure error: {e}")
        return '', -1
    
    def update_thermal_monitor(self, device):
        try:
            props = device.pluginProps
            warn_level = str(props.get("warningPressureLevel", "Moderate"))
            
            pressure, speed_limit = self._read_thermal_pressure()
            
            # Warning evaluation: is current level at-or-above the threshold?
            is_warning = False
            if pressure and warn_level in self._THERMAL_PRESSURE_LEVELS:
                try:
                    current_idx = self._THERMAL_PRESSURE_LEVELS.index(pressure)
                    warn_idx    = self._THERMAL_PRESSURE_LEVELS.index(warn_level)
                    is_warning  = current_idx >= warn_idx
                except ValueError:
                    is_warning = False
            
            # State-change tracking for display + last-change timestamp
            prev_pressure = device.states.get('thermalPressure', '') or ''
            last_change_time = device.states.get('lastChangeTime', '') or ''
            if pressure and prev_pressure and pressure != prev_pressure:
                last_change_time = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
                log(f"Thermal pressure changed: {prev_pressure} -> {pressure} "
                    f"(CPU speed limit {speed_limit}%)")
            
            # Trigger handling for warning state transitions
            prev_warning = self.thermal_warning_states.get(device.id, None)
            if prev_warning is not None and prev_warning != is_warning:
                if is_warning:
                    log(f"Thermal warning: pressure level '{pressure}' "
                        f"reached configured threshold '{warn_level}'")
                    for trigger in indigo.triggers.iter(filter="self.thermalWarning"):
                        try:
                            sel = int(trigger.pluginProps.get("thermalDevice", 0))
                        except (TypeError, ValueError):
                            sel = 0
                        if sel == device.id:
                            indigo.trigger.execute(trigger)
                else:
                    log(f"Thermal returned to normal (pressure: {pressure})")
                    for trigger in indigo.triggers.iter(filter="self.thermalNormal"):
                        try:
                            sel = int(trigger.pluginProps.get("thermalDevice", 0))
                        except (TypeError, ValueError):
                            sel = 0
                        if sel == device.id:
                            indigo.trigger.execute(trigger)
            self.thermal_warning_states[device.id] = is_warning
            
            # Display
            if not pressure:
                status_str = "No data (pmset unavailable)"
            elif pressure == 'Nominal':
                status_str = "Nominal (no throttling)"
            else:
                status_str = f"{pressure} (CPU limited to {speed_limit}%)"
            
            state_list = [
                {'key': 'thermalPressure',      'value': pressure},
                {'key': 'cpuSpeedLimitPercent', 'value': speed_limit if speed_limit >= 0 else 0},
                {'key': 'isWarning',            'value': is_warning},
                {'key': 'lastChangeTime',       'value': last_change_time},
                {'key': 'displayStatus',        'value': status_str},
            ]
            device.updateStatesOnServer(state_list)
            
        except Exception as e:
            log(f"Error updating thermal monitor: {str(e)}", level="ERROR")
    
    ########################################
    # HOST PING MONITOR UPDATE
    ########################################
    
    def update_host_ping_monitor(self, device):
        try:
            props = device.pluginProps
            host  = str(props.get("targetHost", "")).strip()
            if not host:
                device.updateStateOnServer('displayStatus', "Host required")
                return
            
            try:
                pings = max(1, int(props.get("pingsPerCheck", "1")))
            except (TypeError, ValueError):
                pings = 1
            try:
                timeout_s = max(1, int(props.get("pingTimeoutSeconds", "2")))
            except (TypeError, ValueError):
                timeout_s = 2
            try:
                fail_threshold = max(1, int(props.get("failuresToGoDown", "3")))
            except (TypeError, ValueError):
                fail_threshold = 3
            try:
                success_threshold = max(1, int(props.get("successesToGoUp", "2")))
            except (TypeError, ValueError):
                success_threshold = 2
            
            # Run the ping
            ok, latency, loss = self._ping_host(host, pings, timeout_s)
            
            # Pull previous counters
            prev_failures   = device.states.get('consecutiveFailures', 0)  or 0
            prev_successes  = device.states.get('consecutiveSuccesses', 0) or 0
            total_checks    = (device.states.get('totalChecks', 0)   or 0) + 1
            total_failures  = (device.states.get('totalFailures', 0) or 0) + (0 if ok else 1)
            
            if ok:
                consecutive_failures  = 0
                consecutive_successes = prev_successes + 1
            else:
                consecutive_failures  = prev_failures + 1
                consecutive_successes = 0
            
            # Determine current state. If we have no previous state, seed from
            # the result of this very first check.
            prev_up = self.host_up_states.get(device.id, None)
            if prev_up is None:
                is_up = ok
            else:
                # Hysteresis: only change state when crossing the relevant threshold
                if prev_up and consecutive_failures >= fail_threshold:
                    is_up = False
                elif (not prev_up) and consecutive_successes >= success_threshold:
                    is_up = True
                else:
                    is_up = prev_up
            
            now_str = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
            last_up   = device.states.get('lastUpTime', '')   or ''
            last_down = device.states.get('lastDownTime', '') or ''
            last_change_time = device.states.get('lastChangeTime', '') or ''
            if ok:
                last_up = now_str
            else:
                last_down = now_str
            
            # Uptime calculation
            uptime_pct = round(100.0 * (total_checks - total_failures) / total_checks, 2) \
                          if total_checks > 0 else 100.0
            
            # State-change triggers
            if prev_up is not None and prev_up != is_up:
                last_change_time = now_str
                if is_up:
                    log(f"Host up: {host} ({latency} ms)")
                    for trigger in indigo.triggers.iter(filter="self.hostUp"):
                        try:
                            sel = int(trigger.pluginProps.get("hostDevice", 0))
                        except (TypeError, ValueError):
                            sel = 0
                        if sel == device.id:
                            indigo.trigger.execute(trigger)
                    # Cancel any pending host_down delayed triggers
                    for tkey in list(self.pending_triggers.keys()):
                        if tkey.startswith(f"host_down_{device.id}_"):
                            del self.pending_triggers[tkey]
                else:
                    log(f"Host down: {host} (after {consecutive_failures} consecutive failures)")
                    for trigger in indigo.triggers.iter(filter="self.hostDown"):
                        try:
                            sel = int(trigger.pluginProps.get("hostDevice", 0))
                        except (TypeError, ValueError):
                            sel = 0
                        if sel != device.id:
                            continue
                        try:
                            delay = int(trigger.pluginProps.get("delayMinutes", "0"))
                        except (TypeError, ValueError):
                            delay = 0
                        try:
                            repeat = int(trigger.pluginProps.get("repeatMinutes", "0"))
                        except (TypeError, ValueError):
                            repeat = 0
                        self._fire_delayed_or_immediate(device, trigger, 'host_down',
                                                       delay, repeat)
            
            self.host_up_states[device.id] = is_up
            
            # Display status
            if is_up:
                if ok:
                    status = f"Up - {host} ({latency} ms)"
                else:
                    status = (f"Up but flapping - {host} "
                              f"({consecutive_failures}/{fail_threshold} fails)")
            else:
                if ok:
                    status = (f"Down but recovering - {host} "
                              f"({consecutive_successes}/{success_threshold} successes)")
                else:
                    status = f"Down - {host} ({consecutive_failures} fails)"
            
            state_list = [
                {'key': 'onOffState',           'value': is_up},
                {'key': 'isUp',                 'value': is_up},
                {'key': 'latencyMs',            'value': latency},
                {'key': 'packetLossPercent',    'value': loss},
                {'key': 'consecutiveFailures',  'value': consecutive_failures},
                {'key': 'consecutiveSuccesses', 'value': consecutive_successes},
                {'key': 'totalChecks',          'value': total_checks},
                {'key': 'totalFailures',        'value': total_failures},
                {'key': 'uptimePercent',        'value': uptime_pct},
                {'key': 'lastUpTime',           'value': last_up},
                {'key': 'lastDownTime',         'value': last_down},
                {'key': 'lastChangeTime',       'value': last_change_time},
                {'key': 'displayStatus',        'value': status},
            ]
            device.updateStatesOnServer(state_list)
            
            try:
                if is_up:
                    device.updateStateImageOnServer(indigo.kStateImageSel.SensorOn)
                else:
                    device.updateStateImageOnServer(indigo.kStateImageSel.SensorTripped)
            except Exception:
                pass
            
        except Exception as e:
            log(f"Error updating host ping monitor: {str(e)}", level="ERROR")
    
    ########################################
    # SPEED TEST UPDATE
    ########################################
    
    def start_speed_test(self, device):
        """Kick off a speed test in a background thread so we don't block
        runConcurrentThread for 30+ seconds."""
        # Don't start a second test if one is already running for this device
        existing = self.speedtest_threads.get(device.id)
        if existing and existing.is_alive():
            log(f"Speed test already running for {device.name}, skipping new request")
            return
        
        t = threading.Thread(target=self._speed_test_worker, args=(device.id,),
                             daemon=True, name=f"speedtest-{device.id}")
        self.speedtest_threads[device.id] = t
        t.start()
    
    def _speed_test_worker(self, device_id):
        """Background worker: runs the test and pushes states back to the device."""
        try:
            device = indigo.devices[device_id]
        except Exception:
            return
        
        try:
            props        = device.pluginProps
            method       = str(props.get("testMethod", "networkQuality"))
            speedtest_p  = str(props.get("speedtestPath", "/opt/homebrew/bin/speedtest"))
            try:
                timeout_s = max(30, int(props.get("testTimeoutSeconds", "120")))
            except (TypeError, ValueError):
                timeout_s = 120
            try:
                low_dl = float(props.get("lowDownloadThreshold", "50"))
            except (TypeError, ValueError):
                low_dl = 50.0
            try:
                low_ul = float(props.get("lowUploadThreshold", "10"))
            except (TypeError, ValueError):
                low_ul = 10.0
            
            log(f"Starting speed test ({method}) on {device.name}")
            device.updateStateOnServer('isRunning', True)
            device.updateStateOnServer('displayStatus', f"Running {method} test...")
            
            if method == "networkQuality":
                result = self._run_network_quality(timeout_s)
            else:
                result = self._run_ookla_speedtest(speedtest_p, timeout_s)
            
            # Re-fetch device to ensure latest state
            try:
                device = indigo.devices[device_id]
            except Exception:
                return
            
            now_str = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
            
            if result.get('error'):
                log(f"Speed test failed: {result['error']}", level="ERROR")
                state_list = [
                    {'key': 'isRunning',    'value': False},
                    {'key': 'lastError',    'value': result['error']},
                    {'key': 'lastTestTime', 'value': now_str},
                    {'key': 'testMethod',   'value': method},
                    {'key': 'displayStatus','value': f"Failed: {result['error']}"},
                ]
                device.updateStatesOnServer(state_list)
                for trigger in indigo.triggers.iter(filter="self.speedTestFailed"):
                    try:
                        sel = int(trigger.pluginProps.get("speedTestDevice", 0))
                    except (TypeError, ValueError):
                        sel = 0
                    if sel == device.id:
                        indigo.trigger.execute(trigger)
                return
            
            dl  = result.get('downloadMbps', 0.0)
            ul  = result.get('uploadMbps', 0.0)
            idl = result.get('idleLatencyMs', 0.0)
            lod = result.get('loadedLatencyMs', 0.0)
            rpm = result.get('responsiveness', 0)
            jit = result.get('jitterMs', 0.0)
            pl  = result.get('packetLossPercent', 0.0)
            srv = result.get('server', '')
            
            log(f"Speed test complete: down {dl} Mbps, up {ul} Mbps"
                + (f", responsiveness {rpm} RPM" if rpm else "")
                + (f", idle {idl} ms" if idl else ""))
            
            status_bits = [f"↓{dl} Mbps", f"↑{ul} Mbps"]
            if lod:
                status_bits.append(f"loaded {lod} ms")
            elif idl:
                status_bits.append(f"{idl} ms")
            status = " | ".join(status_bits)
            
            state_list = [
                {'key': 'isRunning',          'value': False},
                {'key': 'downloadMbps',       'value': dl},
                {'key': 'uploadMbps',         'value': ul},
                {'key': 'idleLatencyMs',      'value': idl},
                {'key': 'loadedLatencyMs',    'value': lod},
                {'key': 'responsiveness',     'value': rpm},
                {'key': 'jitterMs',           'value': jit},
                {'key': 'packetLossPercent',  'value': pl},
                {'key': 'server',             'value': srv},
                {'key': 'testMethod',         'value': method},
                {'key': 'lastTestTime',       'value': now_str},
                {'key': 'lastError',          'value': ''},
                {'key': 'displayStatus',      'value': status},
            ]
            device.updateStatesOnServer(state_list)
            
            # Complete trigger
            for trigger in indigo.triggers.iter(filter="self.speedTestComplete"):
                try:
                    sel = int(trigger.pluginProps.get("speedTestDevice", 0))
                except (TypeError, ValueError):
                    sel = 0
                if sel == device.id:
                    indigo.trigger.execute(trigger)
            
            # Below-threshold trigger (fires only on transition from OK -> low)
            is_low = (dl > 0 and dl < low_dl) or (ul > 0 and ul < low_ul)
            prev_low = self.speedtest_low_states.get(device.id, False)
            if is_low and not prev_low:
                reason = []
                if dl > 0 and dl < low_dl:
                    reason.append(f"download {dl} < {low_dl}")
                if ul > 0 and ul < low_ul:
                    reason.append(f"upload {ul} < {low_ul}")
                log(f"Speed test below threshold: {', '.join(reason)} Mbps")
                for trigger in indigo.triggers.iter(filter="self.speedTestLow"):
                    try:
                        sel = int(trigger.pluginProps.get("speedTestDevice", 0))
                    except (TypeError, ValueError):
                        sel = 0
                    if sel == device.id:
                        indigo.trigger.execute(trigger)
            self.speedtest_low_states[device.id] = is_low
            
        except Exception as e:
            log(f"Speed test worker error: {str(e)}", level="ERROR")
            try:
                indigo.devices[device_id].updateStateOnServer('isRunning', False)
            except Exception:
                pass
    
    def _run_network_quality(self, timeout_s):
        """Run macOS's built-in networkQuality. Returns dict with metrics or error.
        Fields documented at: https://keith.github.io/xcode-man-pages/networkQuality.8.html
        Throughput fields (dl_throughput, ul_throughput) are in bits per second.
        Responsiveness is in RPM (Round-trips Per Minute, higher is better)."""
        nq_bin = "/usr/bin/networkQuality"
        if not os.path.exists(nq_bin):
            return {'error': "networkQuality not found (requires macOS 12+)"}
        
        try:
            # -c emits machine-readable JSON; -s runs sequential up/down so we
            # get separate dl_responsiveness and ul_responsiveness fields.
            r = subprocess.run([nq_bin, '-c', '-s'],
                               capture_output=True, text=True, timeout=timeout_s)
            if r.returncode != 0:
                return {'error': f"networkQuality rc={r.returncode}: "
                                 f"{(r.stderr or r.stdout).strip()[:200]}"}
            try:
                data = json.loads(r.stdout)
            except json.JSONDecodeError as e:
                return {'error': f"Failed to parse networkQuality JSON: {e}"}
            
            # Throughput in bits per second -> Mbps
            dl_bps = data.get('dl_throughput') or 0
            ul_bps = data.get('ul_throughput') or 0
            dl_mbps = round(dl_bps / 1_000_000.0, 2) if dl_bps else 0.0
            ul_mbps = round(ul_bps / 1_000_000.0, 2) if ul_bps else 0.0
            
            # Responsiveness in RPM. With -s we may get dl_responsiveness and
            # ul_responsiveness; without -s we get a single `responsiveness`.
            # Use the lower (worse) of the two when both are present since that's
            # the one that affects user experience most.
            dl_rpm = data.get('dl_responsiveness') or 0
            ul_rpm = data.get('ul_responsiveness') or 0
            combined_rpm = data.get('responsiveness') or 0
            
            candidates = [v for v in (dl_rpm, ul_rpm, combined_rpm) if v]
            rpm = min(candidates) if candidates else 0
            
            # Idle latency is provided as `base_rtt` in milliseconds
            base_rtt_ms = round(float(data.get('base_rtt') or 0), 1)
            
            # Loaded RTT is derived from responsiveness: 60000ms / RPM
            loaded_rtt_ms = 0.0
            if rpm:
                try:
                    loaded_rtt_ms = round(60000.0 / float(rpm), 1)
                except (ZeroDivisionError, ValueError, TypeError):
                    loaded_rtt_ms = 0.0
            
            return {
                'downloadMbps':      dl_mbps,
                'uploadMbps':        ul_mbps,
                'idleLatencyMs':     base_rtt_ms,
                'loadedLatencyMs':   loaded_rtt_ms,
                'responsiveness':    int(rpm or 0),
                'jitterMs':          0.0,
                'packetLossPercent': 0.0,
                'server':            f"Apple networkQuality ({data.get('interface_name', '?')})",
            }
        except subprocess.TimeoutExpired:
            return {'error': f"Timed out after {timeout_s}s"}
        except Exception as e:
            return {'error': str(e)}
    
    def _run_ookla_speedtest(self, speedtest_bin, timeout_s):
        """Run Ookla speedtest CLI. Returns dict with metrics or error."""
        if not os.path.exists(speedtest_bin):
            return {'error': f"speedtest not found at {speedtest_bin}"}
        
        try:
            r = subprocess.run(
                [speedtest_bin, '--accept-license', '--accept-gdpr', '-f', 'json'],
                capture_output=True, text=True, timeout=timeout_s
            )
            if r.returncode != 0:
                # Ookla sometimes prints meaningful info in stdout even on failure
                return {'error': f"speedtest rc={r.returncode}: "
                                 f"{(r.stderr or r.stdout).strip()[:200]}"}
            try:
                data = json.loads(r.stdout)
            except json.JSONDecodeError as e:
                return {'error': f"Failed to parse speedtest JSON: {e}"}
            
            # Ookla's JSON: bandwidth is in bytes/sec; multiply by 8 / 1_000_000 for Mbps
            dl_bw = (data.get('download') or {}).get('bandwidth') or 0
            ul_bw = (data.get('upload')   or {}).get('bandwidth') or 0
            dl_mbps = round(dl_bw * 8 / 1_000_000.0, 2) if dl_bw else 0.0
            ul_mbps = round(ul_bw * 8 / 1_000_000.0, 2) if ul_bw else 0.0
            
            ping = data.get('ping') or {}
            idle_latency = round(float(ping.get('latency') or 0), 1)
            jitter       = round(float(ping.get('jitter')  or 0), 1)
            
            # loaded latency under download
            dl_lat       = (data.get('download') or {}).get('latency') or {}
            loaded_rtt   = round(float(dl_lat.get('iqm') or dl_lat.get('high') or 0), 1)
            
            loss = round(float(data.get('packetLoss') or 0), 2)
            
            server = data.get('server') or {}
            server_str = f"{server.get('name', '')} ({server.get('location', '')})".strip(' ()')
            
            return {
                'downloadMbps':      dl_mbps,
                'uploadMbps':        ul_mbps,
                'idleLatencyMs':     idle_latency,
                'loadedLatencyMs':   loaded_rtt,
                'responsiveness':    int(round(60000.0 / loaded_rtt)) if loaded_rtt > 0 else 0,
                'jitterMs':          jitter,
                'packetLossPercent': loss,
                'server':            server_str or 'Ookla',
            }
        except subprocess.TimeoutExpired:
            return {'error': f"Timed out after {timeout_s}s"}
        except Exception as e:
            return {'error': str(e)}
    
    ########################################
    # GLANCES REMOTE HOST UPDATE
    ########################################
    
    def _glances_fetch(self, host, port, api_version, endpoint, timeout_s):
        """Fetch a single endpoint from a remote Glances server. Returns
        parsed JSON or raises an exception."""
        url = f"http://{host}:{port}/api/{api_version}/{endpoint}"
        req = urllib.request.Request(url, headers={'User-Agent': 'MacManager-Indigo'})
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            return json.loads(resp.read().decode('utf-8'))
    
    def update_glances_remote_host(self, device):
        try:
            props      = device.pluginProps
            host       = str(props.get("remoteHost", "")).strip()
            port       = str(props.get("remotePort", "61208")).strip()
            api_ver    = str(props.get("apiVersion", "4")).strip()
            try:
                timeout_s = max(1, int(props.get("connectTimeoutSeconds", "5")))
            except (TypeError, ValueError):
                timeout_s = 5
            try:
                cpu_threshold = float(props.get("cpuHighThreshold", "90"))
            except (TypeError, ValueError):
                cpu_threshold = 90.0
            try:
                mem_threshold = float(props.get("memHighThreshold", "90"))
            except (TypeError, ValueError):
                mem_threshold = 90.0
            try:
                high_readings_required = max(1, int(props.get("highReadingsRequired", "3")))
            except (TypeError, ValueError):
                high_readings_required = 3
            
            if not host:
                device.updateStateOnServer('displayStatus', "Host required")
                return
            
            # Fetch all the data we need. If any single fetch fails, we treat
            # the host as unreachable - they're all hitting the same server.
            reachable     = False
            last_error    = ""
            cpu_percent   = 0.0
            mem_percent   = 0.0
            mem_used_gb   = 0.0
            mem_total_gb  = 0.0
            swap_percent  = 0.0
            disk_percent  = 0.0
            disk_used_gb  = 0.0
            disk_total_gb = 0.0
            load1 = load5 = load15 = 0.0
            uptime_hours  = 0.0
            hostname      = ""
            os_name       = ""
            
            try:
                # CPU + memory + load + fs + uptime + system info.
                # Each is an independent endpoint; we run them sequentially
                # because the urllib timeouts are short and we want to fail
                # fast as a unit.
                cpu_data  = self._glances_fetch(host, port, api_ver, "cpu", timeout_s)
                mem_data  = self._glances_fetch(host, port, api_ver, "mem", timeout_s)
                load_data = self._glances_fetch(host, port, api_ver, "load", timeout_s)
                fs_data   = self._glances_fetch(host, port, api_ver, "fs", timeout_s)
                
                # Optional endpoints - failures here don't mark the host
                # unreachable, since core data is already in.
                try:
                    memswap = self._glances_fetch(host, port, api_ver, "memswap", timeout_s)
                    swap_percent = float(memswap.get("percent", 0))
                except Exception:
                    pass
                try:
                    uptime_raw = self._glances_fetch(host, port, api_ver, "uptime", timeout_s)
                    # uptime can return "01:23:45" (string) or seconds (number)
                    if isinstance(uptime_raw, (int, float)):
                        uptime_hours = round(float(uptime_raw) / 3600.0, 1)
                    elif isinstance(uptime_raw, str):
                        parts = uptime_raw.strip(' "\'').split(':')
                        if len(parts) >= 2:
                            try:
                                h = int(parts[0])
                                m = int(parts[1])
                                uptime_hours = round(h + m / 60.0, 1)
                            except ValueError:
                                pass
                except Exception:
                    pass
                try:
                    sys_data = self._glances_fetch(host, port, api_ver, "system", timeout_s)
                    hostname = str(sys_data.get("hostname", ""))
                    os_name  = (f"{sys_data.get('os_name', '')} "
                                f"{sys_data.get('os_version', '')}").strip()
                except Exception:
                    pass
                
                # Parse required data
                cpu_percent  = float(cpu_data.get("total", 0))
                mem_percent  = float(mem_data.get("percent", 0))
                mem_used_gb  = round(float(mem_data.get("used", 0))  / (1024**3), 2)
                mem_total_gb = round(float(mem_data.get("total", 0)) / (1024**3), 2)
                
                load1  = round(float(load_data.get("min1",  0)), 2)
                load5  = round(float(load_data.get("min5",  0)), 2)
                load15 = round(float(load_data.get("min15", 0)), 2)
                
                # File systems: pick the root mount if present, else first entry
                if isinstance(fs_data, list) and fs_data:
                    root_fs = None
                    for fs in fs_data:
                        if fs.get("mnt_point") == "/" or fs.get("mount_point") == "/":
                            root_fs = fs
                            break
                    if root_fs is None:
                        root_fs = fs_data[0]
                    disk_percent  = float(root_fs.get("percent", 0))
                    disk_used_gb  = round(float(root_fs.get("used", 0)) / (1024**3), 2)
                    disk_total_gb = round(
                        float(root_fs.get("size", root_fs.get("total", 0))) / (1024**3), 2)
                
                reachable = True
            except urllib.error.URLError as e:
                last_error = f"Connection error: {e.reason}"
            except urllib.error.HTTPError as e:
                last_error = f"HTTP {e.code}: {e.reason}"
            except (socket.timeout, TimeoutError):
                last_error = "Timed out"
            except json.JSONDecodeError as e:
                last_error = f"Invalid JSON: {e}"
            except Exception as e:
                last_error = f"{e}"
            
            # Reachability tracking & triggers
            prev_failures = device.states.get('consecutiveFailures', 0) or 0
            consecutive_failures = 0 if reachable else (prev_failures + 1)
            
            prev_reachable = self.glances_reachable_states.get(device.id, None)
            last_change_time = device.states.get('lastChangeTime', '') or ''
            now_str = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
            
            if prev_reachable is not None and prev_reachable != reachable:
                last_change_time = now_str
                if reachable:
                    log(f"Glances host reachable: {host}:{port}")
                    for trigger in indigo.triggers.iter(filter="self.glancesHostReachable"):
                        try:
                            sel = int(trigger.pluginProps.get("glancesDevice", 0))
                        except (TypeError, ValueError):
                            sel = 0
                        if sel == device.id:
                            indigo.trigger.execute(trigger)
                    # Cancel any pending unreachable delayed triggers
                    for tkey in list(self.pending_triggers.keys()):
                        if tkey.startswith(f"glances_unreachable_{device.id}_"):
                            del self.pending_triggers[tkey]
                else:
                    log(f"Glances host unreachable: {host}:{port} ({last_error})")
                    for trigger in indigo.triggers.iter(filter="self.glancesHostUnreachable"):
                        try:
                            sel = int(trigger.pluginProps.get("glancesDevice", 0))
                        except (TypeError, ValueError):
                            sel = 0
                        if sel != device.id:
                            continue
                        try:
                            delay = int(trigger.pluginProps.get("delayMinutes", "0"))
                        except (TypeError, ValueError):
                            delay = 0
                        try:
                            repeat = int(trigger.pluginProps.get("repeatMinutes", "0"))
                        except (TypeError, ValueError):
                            repeat = 0
                        self._fire_delayed_or_immediate(device, trigger, 'glances_unreachable',
                                                       delay, repeat)
            self.glances_reachable_states[device.id] = reachable
            
            # CPU-high sustained-reading tracking & trigger
            if reachable:
                if cpu_percent >= cpu_threshold:
                    self.glances_cpu_high_counters[device.id] = \
                        self.glances_cpu_high_counters.get(device.id, 0) + 1
                else:
                    self.glances_cpu_high_counters[device.id] = 0
                
                is_cpu_high = (self.glances_cpu_high_counters.get(device.id, 0)
                               >= high_readings_required)
                prev_cpu_high = self.glances_cpu_high_states.get(device.id, False)
                if is_cpu_high and not prev_cpu_high:
                    log(f"Glances host CPU sustained high: {host} at {cpu_percent}% "
                        f"(threshold {cpu_threshold}%)")
                    for trigger in indigo.triggers.iter(filter="self.glancesCpuHigh"):
                        try:
                            sel = int(trigger.pluginProps.get("glancesDevice", 0))
                        except (TypeError, ValueError):
                            sel = 0
                        if sel == device.id:
                            indigo.trigger.execute(trigger)
                self.glances_cpu_high_states[device.id] = is_cpu_high
                
                # Memory-high tracking
                if mem_percent >= mem_threshold:
                    self.glances_mem_high_counters[device.id] = \
                        self.glances_mem_high_counters.get(device.id, 0) + 1
                else:
                    self.glances_mem_high_counters[device.id] = 0
                
                is_mem_high = (self.glances_mem_high_counters.get(device.id, 0)
                               >= high_readings_required)
                prev_mem_high = self.glances_mem_high_states.get(device.id, False)
                if is_mem_high and not prev_mem_high:
                    log(f"Glances host memory sustained high: {host} at {mem_percent}% "
                        f"(threshold {mem_threshold}%)")
                    for trigger in indigo.triggers.iter(filter="self.glancesMemHigh"):
                        try:
                            sel = int(trigger.pluginProps.get("glancesDevice", 0))
                        except (TypeError, ValueError):
                            sel = 0
                        if sel == device.id:
                            indigo.trigger.execute(trigger)
                self.glances_mem_high_states[device.id] = is_mem_high
            else:
                # Reset counters when host is unreachable - we don't have data
                self.glances_cpu_high_counters[device.id] = 0
                self.glances_mem_high_counters[device.id] = 0
            
            # Display
            if reachable:
                status_str = (f"CPU {round(cpu_percent, 1)}% | "
                              f"Mem {round(mem_percent, 1)}% | "
                              f"Disk {round(disk_percent, 1)}% | "
                              f"Load {load1}")
            else:
                status_str = f"Unreachable ({last_error})" if last_error else "Unreachable"
            
            state_list = [
                {'key': 'isReachable',         'value': reachable},
                {'key': 'cpuPercent',          'value': round(cpu_percent, 1)},
                {'key': 'memoryPercent',       'value': round(mem_percent, 1)},
                {'key': 'memoryUsedGB',        'value': mem_used_gb},
                {'key': 'memoryTotalGB',       'value': mem_total_gb},
                {'key': 'swapPercent',         'value': round(swap_percent, 1)},
                {'key': 'diskPercent',         'value': round(disk_percent, 1)},
                {'key': 'diskUsedGB',          'value': disk_used_gb},
                {'key': 'diskTotalGB',         'value': disk_total_gb},
                {'key': 'loadAverage1',        'value': load1},
                {'key': 'loadAverage5',        'value': load5},
                {'key': 'loadAverage15',       'value': load15},
                {'key': 'uptimeHours',         'value': uptime_hours},
                {'key': 'hostname',            'value': hostname},
                {'key': 'osName',              'value': os_name},
                {'key': 'consecutiveFailures', 'value': consecutive_failures},
                {'key': 'lastError',           'value': last_error},
                {'key': 'lastChangeTime',      'value': last_change_time},
                {'key': 'displayStatus',       'value': status_str},
            ]
            device.updateStatesOnServer(state_list)
            
        except Exception as e:
            log(f"Error updating Glances remote host: {str(e)}", level="ERROR")
    
    ########################################
    # DNS LOOKUP MONITOR UPDATE
    ########################################
    
    def update_dns_lookup_monitor(self, device):
        try:
            props    = device.pluginProps
            hostname = str(props.get("hostname", "")).strip()
            rec_type = str(props.get("recordType", "both")).lower()
            try:
                timeout_s = max(1, int(props.get("resolveTimeoutSeconds", "5")))
            except (TypeError, ValueError):
                timeout_s = 5
            
            if not hostname:
                device.updateStateOnServer('displayStatus', "Hostname required")
                return
            
            ipv4_list  = []
            ipv6_list  = []
            last_error = ""
            resolvable = False
            elapsed_ms = 0.0
            
            # socket.getaddrinfo doesn't take a timeout argument directly;
            # use socket.setdefaulttimeout as a thread-safe-ish workaround.
            # We restore it immediately after so other code isn't affected.
            old_timeout = socket.getdefaulttimeout()
            socket.setdefaulttimeout(timeout_s)
            try:
                start = time.time()
                try:
                    if rec_type == "a":
                        infos = socket.getaddrinfo(hostname, None, socket.AF_INET,
                                                   socket.SOCK_STREAM)
                    elif rec_type == "aaaa":
                        infos = socket.getaddrinfo(hostname, None, socket.AF_INET6,
                                                   socket.SOCK_STREAM)
                    else:
                        infos = socket.getaddrinfo(hostname, None, 0,
                                                   socket.SOCK_STREAM)
                    elapsed_ms = round((time.time() - start) * 1000.0, 1)
                    
                    seen_v4 = set()
                    seen_v6 = set()
                    for fam, _, _, _, sa in infos:
                        addr = sa[0].split('%', 1)[0]
                        if fam == socket.AF_INET and addr not in seen_v4:
                            seen_v4.add(addr)
                            ipv4_list.append(addr)
                        elif fam == socket.AF_INET6 and addr not in seen_v6:
                            seen_v6.add(addr)
                            ipv6_list.append(addr)
                    
                    resolvable = bool(ipv4_list or ipv6_list)
                except socket.gaierror as e:
                    last_error = f"DNS error: {e}"
                except (socket.timeout, TimeoutError):
                    last_error = "Timed out"
                except Exception as e:
                    last_error = f"{e}"
            finally:
                socket.setdefaulttimeout(old_timeout)
            
            # Sort so the "primary" IPv4/IPv6 are deterministic (avoids
            # spurious change triggers from getaddrinfo returning the same
            # set in a different order).
            ipv4_list.sort()
            ipv6_list.sort()
            primary_v4 = ipv4_list[0] if ipv4_list else ""
            primary_v6 = ipv6_list[0] if ipv6_list else ""
            all_v4_str = ", ".join(ipv4_list)
            all_v6_str = ", ".join(ipv6_list)
            
            now_str = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
            last_change_time = device.states.get('lastChangeTime', '') or ''
            
            # Resolvable transition triggers
            prev_resolvable = self.dns_resolvable_states.get(device.id, None)
            if prev_resolvable is not None and prev_resolvable != resolvable:
                last_change_time = now_str
                if resolvable:
                    log(f"DNS resolved: {hostname} -> "
                        f"{primary_v4 or 'no v4'} / {primary_v6 or 'no v6'}")
                    for trigger in indigo.triggers.iter(filter="self.dnsResolved"):
                        try:
                            sel = int(trigger.pluginProps.get("dnsDevice", 0))
                        except (TypeError, ValueError):
                            sel = 0
                        if sel == device.id:
                            indigo.trigger.execute(trigger)
                else:
                    log(f"DNS failed: {hostname} ({last_error})")
                    for trigger in indigo.triggers.iter(filter="self.dnsFailed"):
                        try:
                            sel = int(trigger.pluginProps.get("dnsDevice", 0))
                        except (TypeError, ValueError):
                            sel = 0
                        if sel == device.id:
                            indigo.trigger.execute(trigger)
            self.dns_resolvable_states[device.id] = resolvable
            
            # IP changed triggers - compare against the full sorted list, not
            # just the primary, so we catch e.g. a CDN adding/removing edges.
            prev_v4_csv = self.dns_ipv4_states.get(device.id, None)
            prev_v6_csv = self.dns_ipv6_states.get(device.id, None)
            
            v4_changed = (prev_v4_csv is not None and prev_v4_csv != all_v4_str
                          and all_v4_str and prev_v4_csv)
            v6_changed = (prev_v6_csv is not None and prev_v6_csv != all_v6_str
                          and all_v6_str and prev_v6_csv)
            
            if v4_changed or v6_changed:
                last_change_time = now_str
                bits = []
                if v4_changed:
                    bits.append(f"v4 [{prev_v4_csv}] -> [{all_v4_str}]")
                if v6_changed:
                    bits.append(f"v6 [{prev_v6_csv}] -> [{all_v6_str}]")
                log(f"DNS IP changed for {hostname}: {'; '.join(bits)}")
                
                changed_family = "ipv4" if v4_changed and not v6_changed else \
                                 ("ipv6" if v6_changed and not v4_changed else "any")
                for trigger in indigo.triggers.iter(filter="self.dnsIPChanged"):
                    try:
                        sel = int(trigger.pluginProps.get("dnsDevice", 0))
                    except (TypeError, ValueError):
                        sel = 0
                    if sel != device.id:
                        continue
                    fam = str(trigger.pluginProps.get("ipFamily", "any"))
                    if fam == "any" or fam == changed_family or \
                       (fam == "ipv4" and v4_changed) or (fam == "ipv6" and v6_changed):
                        indigo.trigger.execute(trigger)
            
            self.dns_ipv4_states[device.id] = all_v4_str
            self.dns_ipv6_states[device.id] = all_v6_str
            
            # Display
            if resolvable:
                addr_parts = []
                if primary_v4:
                    addr_parts.append(primary_v4)
                if primary_v6:
                    addr_parts.append(primary_v6)
                extra = ""
                total_addrs = len(ipv4_list) + len(ipv6_list)
                if total_addrs > len(addr_parts):
                    extra = f" (+{total_addrs - len(addr_parts)} more)"
                status_str = f"{hostname} -> {' / '.join(addr_parts)}{extra} ({elapsed_ms} ms)"
            else:
                status_str = f"{hostname}: {last_error or 'no records'}"
            
            state_list = [
                {'key': 'isResolvable',     'value': resolvable},
                {'key': 'resolvedIPv4',     'value': primary_v4},
                {'key': 'resolvedIPv6',     'value': primary_v6},
                {'key': 'allIPv4',          'value': all_v4_str},
                {'key': 'allIPv6',          'value': all_v6_str},
                {'key': 'resolutionTimeMs', 'value': elapsed_ms},
                {'key': 'lastChangeTime',   'value': last_change_time},
                {'key': 'lastError',        'value': last_error},
                {'key': 'displayStatus',    'value': status_str},
            ]
            device.updateStatesOnServer(state_list)
            
        except Exception as e:
            log(f"Error updating DNS lookup monitor: {str(e)}", level="ERROR")
    
    ########################################
    # NEW ACTION HANDLERS
    ########################################
    
    def lockScreen(self, action):
        try:
            # Lock screen using pmset
            result = subprocess.run(['pmset', 'displaysleepnow'], 
                                  capture_output=True, text=True, timeout=5)
            
            if result.returncode == 0:
                log("Screen locked")
            else:
                log(f"Failed to lock screen: {result.stderr}", level="ERROR")
                
        except Exception as e:
            log(f"Error locking screen: {str(e)}", level="ERROR")
    
    def readClipboard(self, action):
        try:
            variable_id = int(action.props.get("variableId", 0))
            
            if variable_id == 0:
                log("No variable selected for clipboard read", level="ERROR")
                return
            
            # Read clipboard using pbpaste
            result = subprocess.run(['pbpaste'], 
                                  capture_output=True, text=True, timeout=5)
            
            if result.returncode == 0:
                clipboard_content = result.stdout
                indigo.variable.updateValue(variable_id, clipboard_content)
                log(f"Clipboard content saved to variable (length: {len(clipboard_content)} chars)")
            else:
                log(f"Failed to read clipboard: {result.stderr}", level="ERROR")
                
        except Exception as e:
            log(f"Error reading clipboard: {str(e)}", level="ERROR")
    
    def backupIndigo(self, action):
        try:
            backup_type = str(action.props.get("backupType", "database"))
            backup_path = str(action.props.get("backupPath", "/Users/Shared/Indigo Backups"))
            
            # Verify backup path is accessible and writable
            if not os.path.exists(backup_path):
                try:
                    os.makedirs(backup_path, exist_ok=True)
                except Exception as e:
                    log(f"Cannot create backup directory: {backup_path} - {str(e)}", level="ERROR")
                    return
            
            # Test write access
            test_file = os.path.join(backup_path, ".test_write")
            try:
                with open(test_file, 'w') as f:
                    f.write("test")
                os.remove(test_file)
            except Exception as e:
                log(f"Backup path is not writable: {backup_path} - {str(e)}", level="ERROR")
                return
            
            # Generate timestamp for backup filename
            timestamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
            
            # Find Indigo installation directory (adaptive to version)
            indigo_base = "/Library/Application Support/Perceptive Automation"
            indigo_dirs = [d for d in os.listdir(indigo_base) if d.startswith("Indigo ")]
            
            if not indigo_dirs:
                log("Could not find Indigo installation directory", level="ERROR")
                return
            
            # Use the first (or only) Indigo directory found
            indigo_dir = os.path.join(indigo_base, indigo_dirs[0])
            databases_dir = os.path.join(indigo_dir, "Databases")
            
            # Find the database file (*.indigoDb)
            if not os.path.exists(databases_dir):
                log(f"Databases directory not found: {databases_dir}", level="ERROR")
                return
            
            db_files = [f for f in os.listdir(databases_dir) if f.endswith(".indiDb")]
            if not db_files:
                log("Could not find any .indigoDb files", level="ERROR")
                return
            
            db_name = db_files[0]
            db_path = os.path.join(databases_dir, db_name)
            
            if backup_type == "database":
                # Database only backup
                zip_file = os.path.join(backup_path, f"Indigo_Database_{timestamp}.zip")
                
                try:
                    # Calculate source size
                    result = subprocess.run(['du', '-sk', db_path], 
                                          capture_output=True, text=True, timeout=10)
                    source_size_kb = int(result.stdout.split()[0])
                    source_size_mb = source_size_kb / 1024
                    
                    # Estimate compressed size (typically 30-50% of original for databases)
                    estimated_mb = source_size_mb * 0.4
                    
                    # Estimate time (roughly 100 MB/sec for compression)
                    estimated_seconds = max(1, int(source_size_mb / 100))
                    
                    log(f"Starting database backup: {db_name} ({source_size_mb:.1f} MB uncompressed, estimated {estimated_mb:.1f} MB compressed, ~{estimated_seconds}s)")
                    start_time = time.time()
                    
                    # Zip the database with original name preserved
                    result = subprocess.run(['ditto', '-c', '-k', '--keepParent', db_path, zip_file], 
                                          capture_output=True, text=True, timeout=60)
                    
                    elapsed = time.time() - start_time
                    
                    # Verify the backup was created and has content
                    if result.returncode != 0:
                        log(f"Backup command failed with return code {result.returncode}", level="ERROR")
                        if result.stderr:
                            log(f"Error details: {result.stderr}", level="ERROR")
                        return
                    
                    if not os.path.exists(zip_file):
                        log(f"Backup file was not created: {zip_file}", level="ERROR")
                        return
                    
                    size_mb = os.path.getsize(zip_file) / (1024 * 1024)
                    
                    if size_mb < 0.1:
                        log(f"WARNING: Backup file is suspiciously small ({size_mb:.1f} MB) - may have failed", level="WARNING")
                        return
                    
                    # Force filesystem sync to flush network writes
                    subprocess.run(['sync'], capture_output=True, timeout=10)
                    time.sleep(1)  # Give network a moment to catch up
                    
                    # Final verification - try to actually read the file to confirm it's accessible
                    try:
                        with open(zip_file, 'rb') as f:
                            f.read(1024)  # Try to read first 1KB
                        log(f"✓ Database backup completed successfully in {elapsed:.1f}s: {zip_file} ({size_mb:.1f} MB)")
                    except Exception as verify_error:
                        log(f"ERROR: Backup file was created but is not accessible: {str(verify_error)}", level="ERROR")
                        log(f"File may exist locally but not be synced to network location", level="ERROR")
                    
                except Exception as e:
                    log(f"Failed to backup database: {str(e)}", level="ERROR")
                    
            elif backup_type == "full":
                # Full library backup - entire Indigo directory
                zip_file = os.path.join(backup_path, f"Indigo_Full_{timestamp}.zip")
                
                try:
                    # Calculate source size
                    result = subprocess.run(['du', '-sk', indigo_dir], 
                                          capture_output=True, text=True, timeout=30)
                    source_size_kb = int(result.stdout.split()[0])
                    source_size_mb = source_size_kb / 1024
                    
                    # Estimate compressed size (typically 30-50% for mixed content)
                    estimated_mb = source_size_mb * 0.4
                    
                    # Estimate time (roughly 100 MB/sec for compression)
                    estimated_seconds = max(2, int(source_size_mb / 100))
                    
                    log(f"Starting full backup: {indigo_dirs[0]} ({source_size_mb:.1f} MB uncompressed, estimated {estimated_mb:.1f} MB compressed, ~{estimated_seconds}s)")
                    start_time = time.time()
                    
                    # Zip the entire Indigo directory
                    result = subprocess.run(['ditto', '-c', '-k', '--keepParent', indigo_dir, zip_file], 
                                          capture_output=True, text=True, timeout=180)
                    
                    elapsed = time.time() - start_time
                    
                    # Verify the backup was created and has content
                    if result.returncode != 0:
                        log(f"Backup command failed with return code {result.returncode}", level="ERROR")
                        if result.stderr:
                            log(f"Error details: {result.stderr}", level="ERROR")
                        return
                    
                    if not os.path.exists(zip_file):
                        log(f"Backup file was not created: {zip_file}", level="ERROR")
                        return
                    
                    size_mb = os.path.getsize(zip_file) / (1024 * 1024)
                    
                    if size_mb < 1.0:
                        log(f"WARNING: Backup file is suspiciously small ({size_mb:.1f} MB) - may have failed", level="WARNING")
                        return
                    
                    # Force filesystem sync to flush network writes
                    subprocess.run(['sync'], capture_output=True, timeout=10)
                    time.sleep(1)  # Give network a moment to catch up
                    
                    # Final verification - try to actually read the file to confirm it's accessible
                    try:
                        with open(zip_file, 'rb') as f:
                            f.read(1024)  # Try to read first 1KB
                        log(f"✓ Full backup completed successfully in {elapsed:.1f}s: {zip_file} ({size_mb:.1f} MB)")
                    except Exception as verify_error:
                        log(f"ERROR: Backup file was created but is not accessible: {str(verify_error)}", level="ERROR")
                        log(f"File may exist locally but not be synced to network location", level="ERROR")
                        
                except Exception as e:
                    log(f"Failed to create full backup: {str(e)}", level="ERROR")
                
        except Exception as e:
            log(f"Error creating Indigo backup: {str(e)}", level="ERROR")
    
    def cancelVolumeUnmountTriggers(self, action):
        try:
            volume_device_id = int(action.props.get("volumeDevice", 0))
            
            if volume_device_id == 0:
                log("No volume device selected", level="ERROR")
                return
            
            # Cancel all pending triggers for this volume
            cancelled_count = 0
            for trigger_key in list(self.pending_triggers.keys()):
                if trigger_key.startswith(f"volume_unmount_{volume_device_id}_"):
                    del self.pending_triggers[trigger_key]
                    cancelled_count += 1
            
            if cancelled_count > 0:
                device = indigo.devices[volume_device_id]
                log(f"Cancelled {cancelled_count} pending unmount trigger(s) for volume: {device.name}")
            else:
                log(f"No pending unmount triggers found for selected volume")
                
        except Exception as e:
            log(f"Error cancelling volume unmount triggers: {str(e)}", level="ERROR")
    
    ########################################
    # NEW NETWORK & SYSTEM ACTION HANDLERS
    ########################################
    
    def forceInternetCheck(self, action, device):
        try:
            log(f"Force connectivity check requested for {device.name}")
            # Force WAN re-lookup by setting counter past threshold
            try:
                refresh_every = max(1, int(device.pluginProps.get("wanRefreshEvery", "10")))
            except (TypeError, ValueError):
                refresh_every = 10
            self.wan_update_counters[device.id] = refresh_every
            self.update_internet_monitor(device)
            self.last_update_times[device.id] = time.time()
        except Exception as e:
            log(f"Error forcing connectivity check: {str(e)}", level="ERROR")
    
    def forcePortCheck(self, action, device):
        try:
            log(f"Force port check requested for {device.name}")
            self.update_port_monitor(device)
            self.last_update_times[device.id] = time.time()
        except Exception as e:
            log(f"Error forcing port check: {str(e)}", level="ERROR")
    
    def timeMachineStartBackup(self, action, device):
        try:
            r = subprocess.run(['tmutil', 'startbackup'],
                               capture_output=True, text=True, timeout=10)
            if r.returncode == 0:
                log(f"Time Machine: backup start requested ({device.name})")
            else:
                log(f"Failed to start Time Machine backup: "
                    f"{r.stderr.strip() or r.stdout.strip()}", level="ERROR")
            # Refresh state shortly so the running flag picks up
            self.last_update_times[device.id] = 0
        except Exception as e:
            log(f"Error starting Time Machine backup: {str(e)}", level="ERROR")
    
    def timeMachineStopBackup(self, action, device):
        try:
            r = subprocess.run(['tmutil', 'stopbackup'],
                               capture_output=True, text=True, timeout=10)
            if r.returncode == 0:
                log(f"Time Machine: backup stop requested ({device.name})")
            else:
                log(f"Failed to stop Time Machine backup: "
                    f"{r.stderr.strip() or r.stdout.strip()}", level="ERROR")
            self.last_update_times[device.id] = 0
        except Exception as e:
            log(f"Error stopping Time Machine backup: {str(e)}", level="ERROR")
    
    def forceHostPingCheck(self, action, device):
        try:
            log(f"Force host ping check requested for {device.name}")
            self.update_host_ping_monitor(device)
            self.last_update_times[device.id] = time.time()
        except Exception as e:
            log(f"Error forcing host ping check: {str(e)}", level="ERROR")
    
    def resetHostPingStats(self, action, device):
        try:
            state_list = [
                {'key': 'totalChecks',          'value': 0},
                {'key': 'totalFailures',        'value': 0},
                {'key': 'uptimePercent',        'value': 100.0},
                {'key': 'consecutiveFailures',  'value': 0},
                {'key': 'consecutiveSuccesses', 'value': 0},
            ]
            device.updateStatesOnServer(state_list)
            log(f"Reset host ping stats for {device.name}")
        except Exception as e:
            log(f"Error resetting host ping stats: {str(e)}", level="ERROR")
    
    def runSpeedTestNow(self, action, device):
        try:
            log(f"Manual speed test requested for {device.name}")
            self.start_speed_test(device)
            # Update last_update_times so the scheduled run doesn't fire
            # immediately after we manually trigger one
            self.last_update_times[device.id] = time.time()
        except Exception as e:
            log(f"Error starting speed test: {str(e)}", level="ERROR")
    
    def forceGlancesPoll(self, action, device):
        try:
            log(f"Force Glances poll requested for {device.name}")
            self.update_glances_remote_host(device)
            self.last_update_times[device.id] = time.time()
        except Exception as e:
            log(f"Error forcing Glances poll: {str(e)}", level="ERROR")
    
    def forceDNSLookup(self, action, device):
        try:
            log(f"Force DNS lookup requested for {device.name}")
            self.update_dns_lookup_monitor(device)
            self.last_update_times[device.id] = time.time()
        except Exception as e:
            log(f"Error forcing DNS lookup: {str(e)}", level="ERROR")




