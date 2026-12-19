"""Constants for the Optoma Projector (Telnet) integration."""

from datetime import timedelta

DOMAIN = "optoma_projector"

DEFAULT_PORT = 23
DEFAULT_PROJECTOR_ID = "00"

CONF_PROJECTOR_ID = "projector_id"
CONF_MAC = "mac"
CONF_SCAN_INTERVAL = "scan_interval"

DEFAULT_SCAN_INTERVAL = 30  # seconds, for power / source / display mode
MIN_SCAN_INTERVAL = 10
LAMP_HOURS_INTERVAL = timedelta(hours=1)  # lamp hours are read at most hourly

# AMX Device Discovery Protocol: devices multicast "AMXB<-Key=Value>..." beacons.
AMX_MULTICAST_GROUP = "239.255.250.250"
AMX_PORT = 9131
# The projector beacons roughly every 35 s; listen a little longer than that
# before falling back to scanning for open telnet ports.
AMX_DISCOVERY_TIMEOUT = 40

TELNET_SCAN_TIMEOUT = 0.6  # per-host TCP connect timeout during subnet scans
TELNET_SCAN_CONCURRENCY = 64
TELNET_SCAN_MAX_HOSTS = 1024  # never scan more than a /22 per adapter

# Command-library setting names used by the entities.
SETTING_POWER = "Power"
SETTING_HOURS = "Hours"
SETTING_INFO = "Information"
SETTING_MODEL = "ModelName"
SETTING_SERIAL = "SerialNumber"
SETTING_MAC = "MACAddress"
SETTING_SOURCE = "Source"
SETTING_MODE = "Mode"
SETTING_REMOTE = "Remote"

REMOTE_ERROR_OPTION = "ERROR"
