// constants.js — static lookup tables, no dependencies

// Baked into the APK at build time. Server's version_code is compared against this.
export const APP_VERSION_CODE = 3;
export const APP_VERSION_NAME = '1.2.0';

/** App PIN lock: no re-prompt within this window after successful unlock (ms). */
export const LOCAL_LOCK_GRACE_MS = 10 * 60 * 1000;

/**
 * Entries per /api/sync/push/ request. Must stay at or below the server's
 * SYNC_PUSH_MAX_ENTRIES (capacity-derived, floor 200) or batches are rejected
 * with 413.
 */
export const SYNC_BATCH_SIZE = 200;

export const CROP_COLORS = {
  maize: '#f97316', tobacco: '#6b7280', sesame: '#d4d4d8', sorghum: '#d97706',
  cotton: '#cbd5e1', pearl_millet: '#78716c', groundnut: '#b45309', soyabean: '#8b5cf6',
  finger_millet: '#a8a29e', potato: '#92400e', sunflower: '#eab308', tea: '#65a30d',
  pepper: '#dc2626', roundnut: '#d97706', sugarcane: '#10b981', cabbage: '#84cc16',
  banana: '#fde047', tomato: '#ef4444', sugarbean: '#c026d3', macademia: '#78350f',
  bambaranuts: '#fcd34d', cowpea: '#4ade80', paprika: '#ea580c', rice: '#3b82f6',
  cassava: '#9a3412', chick_pea: '#facc15', pigeon_pea: '#a3e635', summer_wheat: '#f4c430',
  caster_beans: '#57534e', cocoyam: '#a855f7', tsenza: '#d946ef',
  wheat: '#d4a017', barley: '#b8860b', pea: '#22c55e',
  blueberry: '#4f46e5', mango: '#ffb703', guava: '#86efac', coffee: '#6f4e37', lemon: '#e3e829', orange: '#fb923c', other_citrus: '#ffab5e', pasture_fodder: '#16a34a', fallow: '#bfa094', other_legumes: '#34d399', vegetables: '#fb7185', intercrop: '#14b8a6',
  oats: '#d8c48a', sweet_potato: '#c2703c', onion: '#b565a7', rape_kale: '#3f7d20',
  spinach: '#1f7a3d', carrot: '#fb8500', lettuce: '#8bc34a', broccoli: '#2d6a28',
  cauliflower: '#f0ead6', green_beans: '#3f9142', okra: '#6b8e23', chilli: '#c1121f',
  eggplant: '#5b21b6', cucumber: '#2dd4bf', pumpkin: '#f2994a', watermelon: '#dc143c',
  beetroot: '#7f1d1d', herbs: '#6b9b37', apple: '#e11d48', strawberry: '#f43f5e',
  woodland: '#2f5233', shrubland: '#8a9a5b', grassland: '#a3c586', barefield: '#c2b280',
  water_body: '#1e88e5', wetland: '#4fa8a8', built_up: '#9ca3af',
  other: '#64748b'
};

export const CROP_EMOJI = {
  maize: '🌽', tobacco: '🍃', sesame: '🌿', sorghum: '🌾', cotton: '☁️', pearl_millet: '🌾',
  groundnut: '🥜', soyabean: '🫘', finger_millet: '🌾', potato: '🥔', sunflower: '🌻',
  tea: '🍵', pepper: '🌶️', roundnut: '🥜', sugarcane: '🎋', cabbage: '🥬', banana: '🍌',
  tomato: '🍅', sugarbean: '🫘', macademia: '🌰', bambaranuts: '🥜', cowpea: '🫛',
  paprika: '🌶️', rice: '🍚', cassava: '🍠', chick_pea: '🫘', pigeon_pea: '🫛',
  summer_wheat: '🌾', caster_beans: '🫘', cocoyam: '🍠', tsenza: '🍠',
  wheat: '🌾', barley: '🌾', pea: '🫛',
  blueberry: '🫐', mango: '🥭', guava: '🍈', coffee: '☕', lemon: '🍋', orange: '🍊', other_citrus: '🌳', pasture_fodder: '🌱', fallow: '🟫', other_legumes: '🫛', vegetables: '🥕', intercrop: '🔀',
  oats: '🌾', sweet_potato: '🍠', onion: '🧅', rape_kale: '🥬',
  spinach: '🍃', carrot: '🥕', lettuce: '🥬', broccoli: '🥦',
  cauliflower: '🥦', green_beans: '🫛', okra: '🌿', chilli: '🌶️',
  eggplant: '🍆', cucumber: '🥒', pumpkin: '🎃', watermelon: '🍉',
  beetroot: '🌱', herbs: '🌿', apple: '🍎', strawberry: '🍓',
  woodland: '🌳', shrubland: '🌿', grassland: '🌱', barefield: '🟤',
  water_body: '🌊', wetland: '🪷', built_up: '🏘️',
  other: '🌿'
};
