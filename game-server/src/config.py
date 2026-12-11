#!/usr/bin/env python3
# Game Server Configuration
import os

# Database Configuration
DATABASE_URL = os.getenv('DATABASE_URL', 'mysql+pymysql://safezone:safezone@db/safezone')
DATABASE_POOL_SIZE = int(os.getenv('DATABASE_POOL_SIZE', '64'))

# Cache Configuration
CACHE_URL = os.getenv('CACHE_URL', 'redis://cache:6379/0')
CACHE_MAX_CONNECTIONS = int(os.getenv('CACHE_MAX_CONNECTIONS', '64'))
CACHE_HEALTH_CHECK_INTERVAL = int(os.getenv('CACHE_HEALTH_CHECK_INTERVAL', '30'))

# Manager for API Configuration
MANAGER_API_PORT = int(os.getenv('MANAGER_API_PORT', '5000'))
MANAGER_API_HOST = os.getenv('MANAGER_API_HOST', '0.0.0.0')
MANAGER_API_TOKEN = os.getenv('MANAGER_API_TOKEN', '')
MANAGER_API_TOKEN = MANAGER_API_TOKEN if MANAGER_API_TOKEN else None

# Steam Configuration
STEAM_APP_ID = int(os.getenv('STEAM_APP_ID', '380870')) # 380870 is Project Zomboid
STEAM_APP_BETA = os.getenv('STEAM_APP_BETA', '') # 42.13.1
STEAM_APP_BETA = STEAM_APP_BETA if STEAM_APP_BETA else None
STEAM_INSTALL_DIR = os.getenv('STEAM_INSTALL_DIR', '/opt/steam-apps')

# Where Project Zomboid keeps its data. Saves are expected at
# $ZOMBOID_DATA_DIR/Saves/Multiplayer/<server name> - the one path here most
# likely to differ between installs.
ZOMBOID_DATA_DIR = os.getenv('ZOMBOID_DATA_DIR', '/home/steam/Zomboid')

# Limits on a mod uploaded through the panel (`local_mods.py`): the archive as
# sent, and everything it unpacks to. The second is the one that matters - a zip
# is allowed to claim a tiny size and expand to fill the disk.
MOD_UPLOAD_MAX_BYTES = int(os.getenv('MOD_UPLOAD_MAX_BYTES', str(1024 ** 3)))
MOD_UPLOAD_MAX_EXTRACTED_BYTES = int(os.getenv('MOD_UPLOAD_MAX_EXTRACTED_BYTES',
                                               str(4 * 1024 ** 3)))

# Game version reported by the sleeping-server emulator to the Steam/PZ server
# browser (in the A2S_INFO and RakNet-pong replies). A wrong or missing value
# shows as ping -1 / no player count and the client will not attempt to join,
# so the sleeping server can never be woken.
#
# Build 42 does not write its version to any file on disk - it is compiled into
# the game - so the reliable automatic source is the server's own boot log: the
# game prints its version there every time it starts (including the one-off
# first-boot that provisions a new server). The manager scans that log while the
# server is up, captures the version, and persists it so it can be replayed
# while the server sleeps.
#
# Resolution order, highest priority first:
#   1. GAME_VERSION            - explicit override, pins the value outright.
#   2. captured-from-log value - written to GAME_VERSION_CACHE_FILE at boot.
#   3. GAME_VERSION_FILE       - a file to scan, if some install ever ships one.
#   4. GAME_VERSION_FALLBACK   - last resort so a never-yet-booted server is
#                                still well-formed enough to show a ping.
GAME_VERSION = os.getenv('GAME_VERSION', '')
GAME_VERSION_FILE = os.getenv('GAME_VERSION_FILE', '')
GAME_VERSION_FALLBACK = os.getenv('GAME_VERSION_FALLBACK', '42.20.4')
# Where the version captured from the boot log is persisted, so it survives both
# the server sleeping and this manager restarting. Install-wide, not per-server.
GAME_VERSION_CACHE_FILE = os.getenv(
    'GAME_VERSION_CACHE_FILE', os.path.join(ZOMBOID_DATA_DIR, '.game_version')
)
# How the version is recognised in a boot-log line. Captures the dotted version
# in group 1. Override if a future build changes the wording. Java/JVM version
# lines are filtered out separately before this is applied.
GAME_VERSION_LOG_PATTERN = os.getenv(
    'GAME_VERSION_LOG_PATTERN',
    r'(?i)version\D{0,24}?(\d+\.\d+(?:\.\d+){0,2})'
)

# Server-list wake for a sleeping server. Clicking Join, a client looks the
# server up (A2S_INFO on DefaultPort), tries Steam P2P to its SteamID, and a few
# seconds later sends a direct RakNet join to UDPPort - a capture of a real join
# shows all three. The direct join is the precise signal; the lookups are the
# fallback for a client whose join never arrives.
#
# With wake replies off: WAKE_A2S_THRESHOLD authenticated A2S_INFO queries from
# one source within WAKE_A2S_WINDOW seconds wake the server at once.
#
# With wake replies on: WAKE_LOOKUP_THRESHOLD lookups (one - a Join click sends
# one) start the wake, held WAKE_A2S_HOLD seconds after the latest lookup (at
# most WAKE_A2S_HOLD_MAX after the first) for the direct join, so that join can
# be answered with the message. Against an awake server it came ~5.5s after
# the click's lookup; against a sleeping one it waits for the Steam P2P attempt
# to the (offline) SteamID to give up first, which takes longer - hence 30s.
# The ceiling is generous because a player may browse for minutes before
# clicking Join, and a cap counted from the first lookup cut such a join off.
# No join: it wakes anyway.
WAKE_A2S_THRESHOLD = int(os.getenv('WAKE_A2S_THRESHOLD', '2'))
WAKE_A2S_WINDOW = float(os.getenv('WAKE_A2S_WINDOW', '60'))
WAKE_LOOKUP_THRESHOLD = int(os.getenv('WAKE_LOOKUP_THRESHOLD', '1'))
WAKE_A2S_HOLD = float(os.getenv('WAKE_A2S_HOLD', '30'))
WAKE_A2S_HOLD_MAX = float(os.getenv('WAKE_A2S_HOLD_MAX', '300'))
# What a sleeping server's A2S_INFO changes from the real server's reply: a
# suffix on the name, and the SteamID left out (`omit`, the default) or kept
# (`keep`). Clicking Join, a client asks Steam to connect to the SteamID in the
# reply before it sends its direct join; a sleeping server is not logged in to
# Steam, so with the SteamID present that step fails at once ("The server failed
# to respond") and the direct join - the one this listener answers - is never
# sent. Selecting the server in the list works either way.
WAKE_NAME_SUFFIX = os.getenv('WAKE_NAME_SUFFIX', ' (sleeping)')
WAKE_STEAM_ID = os.getenv('WAKE_STEAM_ID', 'omit').strip().lower()
# When a sleeping server turns a waking join away with its message (see
# raknet_door.py): `connected` denies as soon as the RakNet handshake is done, so
# the listener never receives the player's Steam ticket or Login (which carries
# their password hash); `login` is the fallback for a client that ignores an
# early denial, answering the ticket and denying on Login instead.
WAKE_DENY_AT = os.getenv('WAKE_DENY_AT', 'connected').strip().lower()
# Trace every datagram the sleeping listener sees, with its source address and
# first bytes. Off by default and meant for diagnosing a server that will not
# wake: the game port is public, so anything scanning it writes a log line, and
# those lines record player IP addresses. Turn it on to capture a handshake,
# then turn it back off.
WAKE_DEBUG = os.getenv('WAKE_DEBUG', 'false').lower() == 'true'
# The game server runs beside this manager in the same container, so RCON is a
# loopback connection.
RCON_HOST = os.getenv('RCON_HOST', '127.0.0.1')
# The launch script. SteamCMD installs with `+force_install_dir STEAM_INSTALL_DIR`,
# so the script lands at the install root - but a library-style install puts it
# under `steamapps/common/Project Zomboid Dedicated Server/` instead. This was
# carrying a "points to the wrong server" TODO; making it configurable means a
# wrong guess is one environment variable, not a code change.
SERVER_SCRIPT = os.getenv(
    'SERVER_SCRIPT', os.path.join(STEAM_INSTALL_DIR, 'start-server.sh')
)
# The JVM heap ceiling for the game server, e.g. '4g'. Project Zomboid ships
# `-Xmx8g`, and a host that cannot back 8GB does not get an error: the kernel's
# OOM killer takes the JVM mid-boot, the shell reports "Killed", and the log
# just stops. Blank leaves the installed value alone.
GAME_SERVER_MAX_HEAP = os.getenv('GAME_SERVER_MAX_HEAP', '')
# Garbage collector: Z, G1, Parallel or Serial. The game ships ZGC, which wants
# a large heap and cores to spare for its concurrent work - on a small or older
# machine G1 costs less to run and reserves less memory. Blank keeps the
# installed collector.
GAME_SERVER_GC = os.getenv('GAME_SERVER_GC', '')
# Where those launch parameters live - pzexe reads its `vmArgs` from this file,
# which is how `-Xmx` is set for a dedicated server.
LAUNCH_PARAMS_FILE = os.getenv(
    'LAUNCH_PARAMS_FILE', os.path.join(STEAM_INSTALL_DIR, 'ProjectZomboid64.json')
)
# World archives. Should be its own volume: a backup sharing a volume with the
# thing it protects is not a backup.
BACKUP_DIR = os.getenv('BACKUP_DIR', '/backups')
# How many archives to keep per server after a new one is taken.
BACKUP_KEEP = int(os.getenv('BACKUP_KEEP', '10'))
# Seconds to let a running server flush to disk after `save` before archiving.
BACKUP_QUIESCE_SECONDS = int(os.getenv('BACKUP_QUIESCE_SECONDS', '10'))
# How long a character snapshot waits for the `save` it asked for to reach
# players.db before reading what is there anyway.
CHARACTER_SAVE_TIMEOUT = int(os.getenv('CHARACTER_SAVE_TIMEOUT', '30'))

# In-game item catalog, behind the item picker in Admin > Rewards and
# Admin > Give. Fetched from PZwiki's autogenerated item list - one request for
# the whole set, and it carries the game version it was generated from. Lives
# here rather than on the backend because the backend has no egress at all.
# Base-game items only; modded ids are still typed by hand.
ITEM_CATALOG_URL = os.getenv(
    'ITEM_CATALOG_URL',
    'https://pzwiki.net/w/index.php?title=PZwiki:Item_list&action=raw'
)
# Icons are linked as the image files themselves, under MediaWiki's hashed
# directory layout (`items.icon_path`). Not `Special:FilePath`: that is a page,
# and PZwiki's pages sit behind a Cloudflare challenge an <img> cannot pass.
ITEM_CATALOG_ICON_BASE = os.getenv(
    'ITEM_CATALOG_ICON_BASE',
    'https://pzwiki.net/w/images/'
)
# Reward icons are copied once into the backend's database (`images.py`), so a
# player's page never depends on the wiki. Icons are small; this is generous.
REWARD_ICON_MAX_BYTES = int(os.getenv('REWARD_ICON_MAX_BYTES', str(512 * 1024)))
REWARD_ICON_TIMEOUT = float(os.getenv('REWARD_ICON_TIMEOUT', '10'))

# A week. Item ids change only when the game does.
ITEM_CATALOG_TTL = int(os.getenv('ITEM_CATALOG_TTL', '604800'))
ITEM_CATALOG_TIMEOUT = float(os.getenv('ITEM_CATALOG_TIMEOUT', '30'))

# Community loot-box configs, behind "Import from community" in Admin > Loot
# Boxes. A curated set of box configurations (rewards + drop weights) published
# as JSON on GitHub, so an operator can seed a season without hand-building a
# pool. Fetched here, not on the backend, for the same reason as the item
# catalog: the backend has no egress. Base URL is a directory; the code appends
# `list.json` (the index) and `<id>.json` (one config).
REWARD_BOXES_BASE_URL = os.getenv(
    'REWARD_BOXES_BASE_URL',
    'https://raw.githubusercontent.com/gramthanos/Project-Safezone/main/community/reward-boxes/'
)
# An hour. Curated, but new boxes should show up the same day they are added.
REWARD_BOXES_TTL = int(os.getenv('REWARD_BOXES_TTL', '3600'))
REWARD_BOXES_TIMEOUT = float(os.getenv('REWARD_BOXES_TIMEOUT', '15'))

# Community server-config templates, behind "Templates" in Admin > Servers >
# config. A curated set of INI presets (gameplay tuning, mod lists) published as
# JSON on GitHub, so an operator can adopt a known-good ruleset without editing
# dozens of keys by hand. Fetched here, not on the backend, for the same reason
# as the reward boxes: the backend has no egress. Base URL is a directory; the
# code appends `list.json` (the index) and `<id>.json` (one template).
SERVER_TEMPLATES_BASE_URL = os.getenv(
    'SERVER_TEMPLATES_BASE_URL',
    'https://raw.githubusercontent.com/gramthanos/Project-Safezone/main/community/server-templates/'
)
SERVER_TEMPLATES_TTL = int(os.getenv('SERVER_TEMPLATES_TTL', '3600'))
SERVER_TEMPLATES_TIMEOUT = float(os.getenv('SERVER_TEMPLATES_TIMEOUT', '15'))

# Steam Workshop metadata. Titles and short descriptions for Workshop item ids,
# fetched from Steam's keyless `GetPublishedFileDetails`. Purely cosmetic plus
# one useful check - whether an id exists at all - so it is safe to turn off on
# a host with no outbound HTTP, and the panel degrades to bare ids.
WORKSHOP_METADATA = os.getenv('WORKSHOP_METADATA', 'true').strip().lower() not in ('0', 'false', 'no', 'off')
WORKSHOP_API_URL = os.getenv(
    'WORKSHOP_API_URL',
    'https://api.steampowered.com/ISteamRemoteStorage/GetPublishedFileDetails/v1/'
)
# Collections are the keyless way to get a *list* of mods: somebody else's
# curated set, expanded into its items in the order they arranged them.
WORKSHOP_COLLECTION_API_URL = os.getenv(
    'WORKSHOP_COLLECTION_API_URL',
    'https://api.steampowered.com/ISteamRemoteStorage/GetCollectionDetails/v1/'
)
WORKSHOP_API_TIMEOUT = float(os.getenv('WORKSHOP_API_TIMEOUT', '10'))
# Item details change rarely; a day keeps the panel snappy without going stale
# in any way that matters.
WORKSHOP_CACHE_TTL = int(os.getenv('WORKSHOP_CACHE_TTL', '86400'))
# A "no such item" is cached far more briefly: the usual cause is a typo that is
# corrected within the minute.
WORKSHOP_MISS_CACHE_TTL = int(os.getenv('WORKSHOP_MISS_CACHE_TTL', '600'))

# Manager for Game Server Configuration
MANAGE_GAME_SERVERS_CHANNEL = os.getenv('MANAGE_GAME_SERVERS_CHANNEL', 'game_server_managers')

# Manager for Tasks Configuration
MANAGE_TASKS_CHANNEL = os.getenv('MANAGE_TASKS_CHANNEL', 'task_manage')
# Fallback sweep for pending tasks, in case a pub/sub notification is lost.
TASK_SWEEP_INTERVAL = int(os.getenv('TASK_SWEEP_INTERVAL', '60'))
# A task left 'processing' this long is assumed dead (service restart mid-task)
# and is failed so it stops blocking cleanup and reward reconciliation.
TASK_PROCESSING_TIMEOUT = int(os.getenv('TASK_PROCESSING_TIMEOUT', '600'))

# Outbound email. Lives here rather than in the backend for the same reason the
# webhook relay does: the backend has no egress and no DNS, so it cannot reach a
# mail server at all. Blank SMTP_HOST means "no mail server" - the backend then
# logs the message instead, which keeps a developer's signup flow working.
SMTP_HOST = os.getenv('SMTP_HOST', '')
SMTP_PORT = int(os.getenv('SMTP_PORT', '587'))
SMTP_USER = os.getenv('SMTP_USER', '')
SMTP_PASSWORD = os.getenv('SMTP_PASSWORD', '')
SMTP_TLS = os.getenv('SMTP_TLS', 'true').strip().lower() not in ('0', 'false', 'no', 'off')
SMTP_FROM = os.getenv('SMTP_FROM', '')
SMTP_TIMEOUT = float(os.getenv('SMTP_TIMEOUT', '15'))

# Webhook alerts. The backend owns the subscriptions and composes the message;
# this container is the only one with egress, so it does the posting - see
# `webhook.py` for why the allowlist there matters. `WEBHOOK_EVENT_QUEUE` is the
# Redis list the manager leaves player/server events on for the backend's
# scheduler to drain; it must match `backend/src/utils/webhooks.py::QUEUE_KEY`.
WEBHOOK_TIMEOUT = float(os.getenv('WEBHOOK_TIMEOUT', '10'))

# Web Push (browser notifications) - see `push.py`. The VAPID key is created on
# first use and must persist: every browser subscribed against it, so it lives
# on the game_data volume next to the cached game version. PUSH_SUBJECT is the
# contact push services are given when the backend's site address is not https.
PUSH_VAPID_KEY_FILE = os.getenv(
    'PUSH_VAPID_KEY_FILE', os.path.join(ZOMBOID_DATA_DIR, '.push_vapid_key.pem')
)
PUSH_SUBJECT = os.getenv('PUSH_SUBJECT', 'mailto:admin@localhost')
PUSH_TIMEOUT = float(os.getenv('PUSH_TIMEOUT', '10'))
# Kept-alive connections opened to one push service per batch, and the most
# requests one batch may carry.
PUSH_CONNECTIONS_PER_HOST = int(os.getenv('PUSH_CONNECTIONS_PER_HOST', '4'))
PUSH_MAX_WORKERS = int(os.getenv('PUSH_MAX_WORKERS', '16'))
PUSH_MAX_BATCH = int(os.getenv('PUSH_MAX_BATCH', '1000'))
WEBHOOK_EVENT_QUEUE = os.getenv('WEBHOOK_EVENT_QUEUE', 'webhook:events')
# A cap rather than an unbounded list: if nothing is draining, the useful thing
# to keep is the recent past, not an afternoon of stale joins.
WEBHOOK_EVENT_QUEUE_MAX = int(os.getenv('WEBHOOK_EVENT_QUEUE_MAX', '500'))
WEBHOOK_EVENT_QUEUE_TTL = int(os.getenv('WEBHOOK_EVENT_QUEUE_TTL', '3600'))

# Maintenance (see `maintenance.py` and `manager_maintenance.py`). While the hold
# key exists no server launches the game or listens for a wake, which is what
# makes it safe to replace files every server shares. The worker keeps it alive
# on a short TTL, so a worker that dies cannot leave the stack down for good -
# the servers come back on their own within MAINTENANCE_HOLD_TTL seconds.
MAINTENANCE_HOLD_KEY = os.getenv('MAINTENANCE_HOLD_KEY', 'maintenance:hold')
MAINTENANCE_HOLD_TTL = int(os.getenv('MAINTENANCE_HOLD_TTL', '60'))
# How long every server gets to save and quit once the hold is placed, before
# the run is abandoned and the servers are released again.
MAINTENANCE_STOP_TIMEOUT = int(os.getenv('MAINTENANCE_STOP_TIMEOUT', '300'))
# A game check is a SteamCMD run. Cron decides the regular cadence; this is the
# floor for the extra checks a server going down triggers.
MAINTENANCE_GAME_CHECK_MIN_INTERVAL = int(os.getenv('MAINTENANCE_GAME_CHECK_MIN_INTERVAL', '600'))
MAINTENANCE_MODS_CHECK_MIN_INTERVAL = int(os.getenv('MAINTENANCE_MODS_CHECK_MIN_INTERVAL', '60'))

# Console command acknowledgement: a server manager reports whether a dispatched
# command actually reached the game server's stdin, under `cmd_ack:<id>`.
COMMAND_ACK_PREFIX = os.getenv('COMMAND_ACK_PREFIX', 'cmd_ack:')
COMMAND_ACK_TIMEOUT = float(os.getenv('COMMAND_ACK_TIMEOUT', '5'))
COMMAND_ACK_TTL = int(os.getenv('COMMAND_ACK_TTL', '60'))
