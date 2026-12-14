"""Figure 2 (revision 2): offline capture and idempotent batch synchronisation in Geo-Crop Collector 1.2.0.
Checked against the released APK (1 Sep 2026): entries.js buildDraft assigns the client UUID at capture;
export.js sendToServer sends all entries and only back-fills a UUID for older entries; utils.js persist keeps it;
backend/apps/sync/urls.py push_view."""
import sys
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
from matplotlib.patches import FancyBboxPatch, Rectangle

OUT = sys.argv[1]
plt.rcParams['font.family'] = 'DejaVu Sans'
W, H = 7.6, 9.3
fig = plt.figure(figsize=(W, H), dpi=300)
ax = fig.add_axes([0, 0, 1, 1]); ax.set_xlim(0, 100); ax.set_ylim(3, 125.5); ax.axis('off')

lanes = {'user': 12, 'app': 35, 'api': 63, 'db': 88}
heads = {'user': 'Field collector', 'app': 'Mobile app\n(on-device storage)', 'api': 'Django REST API\n/api/sync/push/', 'db': 'PostgreSQL /\nPostGIS'}
TOP, BOT = 118, 4
for k, x in lanes.items():
    ax.add_patch(FancyBboxPatch((x - 10.5, TOP), 21, 6.5, boxstyle='round,pad=0.3', fc='#E8EEF6', ec='#1F3A5F', lw=1))
    ax.text(x, TOP + 3.25, heads[k], ha='center', va='center', fontsize=7.6, weight='bold', color='#1F3A5F')
    ax.plot([x, x], [BOT, TOP], ls=(0, (4, 3)), color='#7A7A7A', lw=0.8, zorder=0)


def msg(a, b, y, text, dashed=False, color='#222222', bg=None):
    xa, xb = lanes[a], lanes[b]
    ax.annotate('', xy=(xb, y), xytext=(xa, y),
                arrowprops=dict(arrowstyle='-|>', lw=1.0, color=color, ls='--' if dashed else '-', shrinkA=0, shrinkB=0))
    ax.text((xa + xb) / 2, y + 0.9, text, ha='center', va='bottom', fontsize=6.6, color=color,
            bbox=dict(fc=bg, ec='none', pad=0.6) if bg else None)


def selfmsg(a, y, text, bg=None):
    x = lanes[a]
    ax.annotate('', xy=(x + 0.3, y - 2.2), xytext=(x + 0.3, y),
                arrowprops=dict(arrowstyle='-|>', lw=0.9, color='#222222', connectionstyle='arc3,rad=-1.4'))
    ax.text(x + 3.6, y - 1.1, text, ha='left', va='center', fontsize=6.6, linespacing=1.35,
            bbox=dict(fc=bg, ec='none', pad=0.6) if bg else None)


def frame(x0, x1, y0, y1, tag, cond, fc='none'):
    ax.add_patch(Rectangle((x0, y0), x1 - x0, y1 - y0, fill=fc != 'none', fc=fc, ec='#333333', lw=0.9, zorder=0))
    ax.add_patch(Rectangle((x0, y1 - 3), len(tag) * 1.15 + 2.5, 3, fc='#E6E6E6', ec='#333333', lw=0.9))
    ax.text(x0 + 1.2, y1 - 1.5, tag, fontsize=6.8, weight='bold', va='center')
    ax.text(x0 + len(tag) * 1.15 + 4, y1 - 1.5, cond, fontsize=6.6, style='italic', va='center')


# ── Offline capture ─────────────────────────────────────────────────────
ax.add_patch(Rectangle((1, 84), 98, 31, fc='#FFF7E6', ec='#E0A030', lw=0.8, zorder=-1))
ax.text(2.2, 113.3, 'OFFLINE CAPTURE (no network required)', fontsize=6.8, weight='bold', color='#B06C00')
msg('user', 'app', 108, 'select survey, sector and crop(s)', bg='#FFF7E6')
msg('user', 'app', 102, 'draw polygon or capture GPS point', bg='#FFF7E6')
selfmsg('app', 98, 'check geometry, survey and sector', bg='#FFF7E6')
selfmsg('app', 92.5, 'save entry as GeoJSON feature in local storage,\nwith a new client_uuid (UUIDv4) fixed at capture', bg='#FFF7E6')
msg('app', 'user', 86.6, 'entry listed on map and in entry list', dashed=True, bg='#FFF7E6')

# ── Upload ──────────────────────────────────────────────────────────────
ax.add_patch(Rectangle((1, 4.5), 98, 77.5, fc='#EEF7F0', ec='#4C9A60', lw=0.8, zorder=-1))
ax.text(2.2, 80, 'UPLOAD WHEN CONNECTED (user taps “Send to Server”)', fontsize=6.8, weight='bold', color='#2E6B3E')
msg('user', 'app', 74.5, 'Send to Server', bg='#EEF7F0')
selfmsg('app', 70.5, 'prepare all entries on the device (already uploaded ones\nincluded); an older entry without a client_uuid gets one now', bg='#EEF7F0')

frame(4, 97, 12, 63, 'loop', 'for each batch of ≤ 200 entries')
msg('app', 'api', 56.5, 'POST {entries:[…]}  (JWT bearer token)', bg='#EEF7F0')
msg('api', 'db', 51, 'one query: which client_uuids already exist?', bg='#EEF7F0')
msg('db', 'api', 46.5, 'existing client_uuids', dashed=True, bg='#EEF7F0')
frame(46, 96, 20, 43.5, 'alt', 'per entry')
ax.text(48, 39.2, '[client_uuid new, entry valid]', fontsize=6.4, style='italic', bbox=dict(fc='#EEF7F0', ec='none', pad=0.6))
msg('api', 'db', 35.5, 'INSERT in savepoint (client_uuid UNIQUE)', bg='#EEF7F0')
ax.plot([46, 96], [32.3, 32.3], ls=(0, (4, 3)), color='#333333', lw=0.8)
ax.text(48, 30, '[client_uuid exists, or UNIQUE violation from a concurrent push]  → skipped', fontsize=6.3, style='italic', bbox=dict(fc='#EEF7F0', ec='none', pad=0.6))
ax.plot([46, 96], [27.6, 27.6], ls=(0, (4, 3)), color='#333333', lw=0.8)
ax.text(48, 25.3, '[entry fails validation]  → error {index, errors}', fontsize=6.3, style='italic', bbox=dict(fc='#EEF7F0', ec='none', pad=0.6))
ax.text(48, 22.3, 'a validation attached by a collector or viewer is ignored', fontsize=6.0, color='#555555', bbox=dict(fc='#EEF7F0', ec='none', pad=0.6))
msg('api', 'app', 15.5, '201 Created, or 207 Multi-Status if any errors; {created, skipped, errors}', dashed=True, bg='#EEF7F0')
msg('app', 'user', 7.5, 'report: n created, n already on server, n errors', dashed=True, bg='#EEF7F0')

fig.savefig(OUT, dpi=300)
print('saved', OUT)
