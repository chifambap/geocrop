// map.js — Leaflet map init, layers, drawing tools

import { state } from './state.js';
import { CROP_COLORS, CROP_EMOJI } from './constants.js';
import { showHint, cap, esc } from './utils.js';

// Callbacks wired by app.js to avoid circular deps
let _onLayerClick = null;
let _onDrawCreated = null;
let _onDrawDeleted = null;
let _onDrawEdited = null;

export function setLayerClickCallback(fn) { _onLayerClick = fn; }
export function setDrawCreatedCallback(fn) { _onDrawCreated = fn; }
export function setDrawDeletedCallback(fn) { _onDrawDeleted = fn; }
export function setDrawEditedCallback(fn) { _onDrawEdited = fn; }

export function initMap() {
  state.map = L.map('map', {
    zoomControl: true,
    rotate: true,
    bearing: 0,
    touchRotate: true,
    shiftKeyRotate: true,
    rotateControl: false,   // we use our own compass rose instead
    layers: []
  }).setView([-19.0154, 29.1549], 7);

  // Base layers
  state.noneLayer = L.tileLayer('', { attribution: 'No base map' });
  state.osmLayer = L.tileLayer('https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png', {
    attribution: '© <a href="https://openstreetmap.org">OpenStreetMap</a>',
    maxZoom: 19
  });
  state.satelliteLayer = L.tileLayer('https://mt{s}.google.com/vt/lyrs=y&x={x}&y={y}&z={z}', {
    attribution: '© Google',
    maxZoom: 21,
    subdomains: ['0', '1', '2', '3']
  });

  state.osmLayer.addTo(state.map);

  state.activeLayerCtrl = L.control.layers(
    {
      '⬜ None': state.noneLayer,
      '🗺️ OpenStreetMap': state.osmLayer,
      '🛰️ Google Satellite': state.satelliteLayer
    },
    {},
    { position: 'topright', collapsed: true }
  ).addTo(state.map);

  state.drawnItems = new L.FeatureGroup().addTo(state.map);
  updateDrawControl();

  state.map.on(L.Draw.Event.CREATED, e => {
    if (state.mode !== 'collect') return;
    if (state.pendingLayer) state.drawnItems.removeLayer(state.pendingLayer);
    state.pendingLayer = e.layer;
    styleLayer(state.pendingLayer, null);
    state.drawnItems.addLayer(state.pendingLayer);
    showHint(false);
    if (_onDrawCreated) _onDrawCreated();
  });

  // Fires after the toolbar's delete tool removes one or more shapes and the
  // user taps Save. e.layers only ever holds what was actually removed here —
  // it does not touch state.fields itself, so the app-level callback below
  // reconciles the saved-entry list (and clears a deleted in-progress draw).
  state.map.on(L.Draw.Event.DELETED, e => {
    if (state.mode !== 'collect') return;
    const deletedIndices = [];
    let pendingWasDeleted = false;
    e.layers.eachLayer(layer => {
      if (layer === state.pendingLayer) pendingWasDeleted = true;
      if (layer._fi !== undefined) deletedIndices.push(layer._fi);
    });
    if (pendingWasDeleted) state.pendingLayer = null;
    if (_onDrawDeleted) _onDrawDeleted(deletedIndices, pendingWasDeleted);
  });

  // Fires after the toolbar's Edit tool moves/reshapes a shape and the user
  // taps Save. Leaflet updates the on-map layer itself, but state.fields
  // (the persisted source of truth) is a separate object — without this,
  // the next rebuildLayers() call anywhere in the app (switching mode,
  // deleting an unrelated entry, ...) rebuilds every layer fresh from the
  // now-stale state.fields and the edit visually "snaps back."
  state.map.on(L.Draw.Event.EDITED, e => {
    if (state.mode !== 'collect') return;
    const edits = [];
    e.layers.eachLayer(layer => {
      if (layer._fi === undefined) return;
      edits.push({ index: layer._fi, geometry: layerToGeometry(layer) });
    });
    if (edits.length && _onDrawEdited) _onDrawEdited(edits);
  });

  state.map.on('click', e => {
    // Auto-collapse sidebar on mobile map click
    const sidebar = document.getElementById('sidebar');
    const btn = document.getElementById('sidebar-toggle');
    if (sidebar.classList.contains('open') && window.innerWidth <= 768) {
      sidebar.classList.remove('open');
      btn.textContent = '📋 ' + (window.t ? window.t('map.showpanel','Show Panel') : 'Show Panel');
    }

    // Validation hit finding
    if (state.mode !== 'validate') return;
    let hit = null;
    state.drawnItems.eachLayer(l => {
      if (l._isPending) return;
      if (l.getLatLng && l.getLatLng().distanceTo(e.latlng) < 30) hit = l;
      else if (l.getBounds && l.getBounds().contains(e.latlng)) hit = l;
    });
    if (hit && hit._fi !== undefined && _onLayerClick) {
      _onLayerClick(hit._fi);
    }
  });

  if (navigator.geolocation) {
    navigator.geolocation.getCurrentPosition(
      p => state.map.setView([p.coords.latitude, p.coords.longitude], 13),
      () => {}
    );
  }

  // Scale bar (dynamic — updates automatically on zoom, metric only)
  L.control.scale({
    position: 'bottomleft',
    metric: true,
    imperial: false,
    maxWidth: 160
  }).addTo(state.map);

  // Compass rose — magnetometer-based (like Garmin GPS), draggable, double-tap to hide
  const compass = document.getElementById('compass-rose');
  if (compass) {
    let deviceHeading = null;  // degrees from true north (null = no sensor)

    // Update compass rotation: combines device heading + map bearing
    function updateCompass() {
      const mapBearing = state.map.getBearing();
      const heading = deviceHeading !== null ? deviceHeading : 0;
      compass.style.transform = `rotate(${-(heading + mapBearing)}deg)`;
    }

    // Device orientation handler — reads magnetometer
    function onOrientation(e) {
      if (e.webkitCompassHeading !== undefined) {
        // iOS: webkitCompassHeading is degrees from magnetic north (0-360)
        deviceHeading = e.webkitCompassHeading;
      } else if (e.alpha !== null) {
        // Android: alpha is degrees relative to screen, invert for compass heading
        deviceHeading = (360 - e.alpha) % 360;
      }
      updateCompass();
    }

    // Start listening for device orientation (magnetometer)
    function startCompass() {
      if ('ondeviceorientationabsolute' in window) {
        // Android: absolute gives true north
        window.addEventListener('deviceorientationabsolute', onOrientation);
      } else if ('ondeviceorientation' in window) {
        // iOS / fallback: relative orientation
        window.addEventListener('deviceorientation', onOrientation);
      }
    }

    // iOS 13+ requires permission request (must be triggered by user gesture)
    async function requestPermissionAndStart() {
      if (typeof DeviceOrientationEvent !== 'undefined' &&
          typeof DeviceOrientationEvent.requestPermission === 'function') {
        try {
          const perm = await DeviceOrientationEvent.requestPermission();
          if (perm === 'granted') startCompass();
        } catch (_) { /* user denied */ }
      } else {
        startCompass();
      }
    }

    // Start sensor immediately (works on Android + desktop)
    requestPermissionAndStart();

    // Also update when map is manually rotated
    state.map.on('rotate', updateCompass);

    // Single click: reset map north (skip if just dragged)
    // On iOS, also triggers permission request if sensor not yet active
    let wasDragged = false;
    compass.addEventListener('click', async () => {
      if (wasDragged) { wasDragged = false; return; }
      // If no sensor data yet, try requesting permission (iOS)
      if (deviceHeading === null) {
        await requestPermissionAndStart();
      }
      state.map.setBearing(0);
    });

    // Double-click: hide compass
    compass.addEventListener('dblclick', e => {
      e.stopPropagation();
      compass.style.display = 'none';
      localStorage.setItem('gc_compass_hidden', '1');
    });

    // Drag support
    let dragging = false, offsetX = 0, offsetY = 0;
    compass.addEventListener('pointerdown', e => {
      dragging = false;
      offsetX = e.clientX - compass.getBoundingClientRect().left;
      offsetY = e.clientY - compass.getBoundingClientRect().top;
      compass.setPointerCapture(e.pointerId);

      const onMove = ev => {
        dragging = true;
        const wrap = document.getElementById('map-wrap').getBoundingClientRect();
        compass.style.right = 'auto';
        compass.style.left = (ev.clientX - wrap.left - offsetX) + 'px';
        compass.style.top = (ev.clientY - wrap.top - offsetY) + 'px';
      };
      const onUp = () => {
        compass.removeEventListener('pointermove', onMove);
        compass.removeEventListener('pointerup', onUp);
        if (dragging) {
          wasDragged = true;
          localStorage.setItem('gc_compass_pos', JSON.stringify({
            left: compass.style.left, top: compass.style.top
          }));
        }
      };
      compass.addEventListener('pointermove', onMove);
      compass.addEventListener('pointerup', onUp);
    });

    // Restore saved position
    const saved = localStorage.getItem('gc_compass_pos');
    if (saved) {
      const pos = JSON.parse(saved);
      compass.style.right = 'auto';
      compass.style.left = pos.left;
      compass.style.top = pos.top;
    }

    // Restore hidden state
    if (localStorage.getItem('gc_compass_hidden') === '1') {
      compass.style.display = 'none';
    }
  }
}

// Re-show compass (called from UI toggle)
export function toggleCompass() {
  const compass = document.getElementById('compass-rose');
  if (!compass) return;
  const hidden = compass.style.display === 'none';
  compass.style.display = hidden ? '' : 'none';
  localStorage.setItem('gc_compass_hidden', hidden ? '0' : '1');
}
window.toggleCompass = toggleCompass;

// Toggle two-finger map rotation on/off
export function toggleRotation() {
  if (!state.map) return;
  const btn = document.getElementById('map-rotate-btn');
  const locked = localStorage.getItem('gc_rotate_locked') === '1';
  if (locked) {
    state.map.touchRotate.enable();
    if (state.map.shiftKeyRotate) state.map.shiftKeyRotate.rotate = true;
    localStorage.setItem('gc_rotate_locked', '0');
    if (btn) btn.textContent = '🔓';
    if (btn) btn.title = 'Rotation on — tap to lock';
  } else {
    state.map.touchRotate.disable();
    if (state.map.shiftKeyRotate) state.map.shiftKeyRotate.rotate = false;
    state.map.setBearing(0);
    localStorage.setItem('gc_rotate_locked', '1');
    if (btn) btn.textContent = '🔒';
    if (btn) btn.title = 'Rotation locked — tap to unlock';
  }
}
window.toggleRotation = toggleRotation;

// Apply saved rotation lock state on startup
export function applyRotationLock() {
  if (localStorage.getItem('gc_rotate_locked') === '1') {
    if (state.map) {
      state.map.touchRotate.disable();
      if (state.map.shiftKeyRotate) state.map.shiftKeyRotate.rotate = false;
    }
    const btn = document.getElementById('map-rotate-btn');
    if (btn) { btn.textContent = '🔒'; btn.title = 'Rotation locked — tap to unlock'; }
  }
}
window.applyRotationLock = applyRotationLock;

export function updateDrawControl() {
  if (state.drawControl) state.map.removeControl(state.drawControl);
  state.drawControl = null;

  if (state.mode !== 'collect' || !localStorage.getItem('gc_access')) {
    showHint(false);
    return;
  }

  state.drawControl = new L.Control.Draw({
    position: 'topleft',
    draw: {
      // allowIntersection:false stops a boundary whose edges cross from being
      // closed at all — Leaflet refuses the last vertex and shows "Shape edges
      // cannot cross!". Catching it here is far better than on save: the
      // collector is still standing in the field and can simply carry on
      // drawing, and a self-intersecting ring has an undefined area, so it
      // would otherwise be recorded as zero hectares.
      polygon: {
        allowIntersection: false,
        showArea: true,
        drawError: { color: '#e63946', timeout: 2500 },
        shapeOptions: { color: '#2d6a28', fillOpacity: 0.2 }
      },
      marker: {},
      polyline: false, circle: false, rectangle: false, circlemarker: false
    },
    // remove:{} shows the trash-can tool right below Edit — select a shape,
    // tap Save to confirm (or Cancel to back out), mirroring Edit's own flow.
    edit: { featureGroup: state.drawnItems, remove: {} }
  });
  state.map.addControl(state.drawControl);
  showHint(true);
}

export function startDraw(type) {
  if (!state.drawControl || !state.map) return;
  if (type === 'polygon') new L.Draw.Polygon(state.map, state.drawControl.options.draw.polygon).enable();
  if (type === 'marker')  new L.Draw.Marker(state.map,  state.drawControl.options.draw.marker).enable();
}

export function styleLayer(layer, cropType) {
  const color = cropType ? (CROP_COLORS[cropType] || '#64748b') : '#94a3b8';
  if (layer.setStyle) {
    layer.setStyle({ color, fillColor: color, fillOpacity: cropType ? 0.25 : 0.1, weight: 2.5 });
  } else if (layer.setIcon) {
    layer.setIcon(L.divIcon({
      html: `<div style="background:${color};width:18px;height:18px;border-radius:50%;border:3px solid #fff;box-shadow:0 2px 8px rgba(0,0,0,.3)"></div>`,
      className: '', iconAnchor: [9, 9]
    }));
  }
}

export function rebuildLayers() {
  state.drawnItems.clearLayers();
  state.fields.forEach((f, i) => {
    const layer = createLayer(f.geometry);
    if (!layer) return;
    layer._fi = i;
    styleLayer(layer, f.properties.cropType);
    layer.bindPopup(makePopup(f));
    layer.on('click', () => {
      if (state.mode === 'validate' && _onLayerClick) _onLayerClick(i);
    });
    state.drawnItems.addLayer(layer);
    f._layer = layer;
  });
}

export function createLayer(geo) {
  if (!geo) return null;
  if (geo.type === 'Point') {
    const [lng, lat] = geo.coordinates;
    return L.marker([lat, lng]);
  }
  if (geo.type === 'Polygon') {
    return L.polygon(geo.coordinates[0].map(c => [c[1], c[0]]));
  }
  return null;
}

// Inverse of createLayer() — a Leaflet layer back to GeoJSON, used after the
// toolbar's edit tool moves/reshapes an already-saved layer (see the
// L.Draw.Event.EDITED handler in initMap()). Mirrors the same conversion
// buildDraft() in entries.js does for a freshly-drawn shape.
export function layerToGeometry(layer) {
  if (layer.getLatLng) {
    const ll = layer.getLatLng();
    return { type: 'Point', coordinates: [ll.lng, ll.lat] };
  }
  const raw = layer.getLatLngs()[0].map(p => [p.lng, p.lat]);
  const closed = (raw[0][0] !== raw[raw.length - 1][0]) ? [...raw, raw[0]] : raw;
  return { type: 'Polygon', coordinates: [closed] };
}

export function makePopup(f) {
  const p = f.properties;
  const e = CROP_EMOJI[p.cropType] || '🌿';
  return `<b>${e} ${esc(cap(p.cropType))}</b><br>
    ${p.growthStage ? '📈 ' + esc(p.growthStage) + '<br>' : ''}
    ${p.cropCondition ? '🌾 ' + esc(cap(p.cropCondition.replace('_', ' '))) + '<br>' : ''}
    ${p.irrigation ? '💧 ' + esc(p.irrigation) + '<br>' : ''}
    ${p.plantingDate ? '📅 Planted: ' + esc(p.plantingDate) + '<br>' : ''}
    ${p.notes ? '📝 ' + esc(p.notes) + '<br>' : ''}
    ${p.validation ? '✅ ' + esc(p.validation.status) + ' (' + esc(p.validation.confidence) + '⭐)<br>' : ''}
    <small style="color:#888">${new Date(p.timestamp).toLocaleDateString()}</small>`;
}

export function rebuildLayerControl() {
  if (state.activeLayerCtrl) {
    state.map.removeControl(state.activeLayerCtrl);
    state.activeLayerCtrl = null;
  }

  const overlays = {};
  Object.keys(state.mbtilesLayers).forEach(id => {
    const btn = document.getElementById(`mbt-btn-${id}`);
    const label = btn
      ? btn.closest('div').querySelector('div').textContent.trim()
      : `Layer ${id}`;
    overlays[label] = state.mbtilesLayers[id];
  });
  Object.keys(state.overlayLayers).forEach(id => {
    const name = state.overlayLayers[id]._overlayName || `Route ${id}`;
    overlays['📍 ' + name] = state.overlayLayers[id];
  });
  // Local layers (on-device)
  Object.keys(state.localMBTilesLayers).forEach(key => {
    const layer = state.localMBTilesLayers[key];
    const name = layer._overlayName || key;
    overlays['📱 ' + name] = layer;
  });
  Object.keys(state.localOverlayLayers).forEach(key => {
    const layer = state.localOverlayLayers[key];
    const name = layer._overlayName || key;
    overlays['📱 ' + name] = layer;
  });

  if (state.offlineMode) {
    state.activeLayerCtrl = L.control.layers(
      overlays, {}, { position: 'topright', collapsed: true }
    ).addTo(state.map);
  } else {
    state.activeLayerCtrl = L.control.layers(
      {
        '⬜ None': state.noneLayer,
        '🗺️ OpenStreetMap': state.osmLayer,
        '🛰️ Google Satellite': state.satelliteLayer
      },
      overlays,
      { position: 'topright', collapsed: true }
    ).addTo(state.map);
  }
}
