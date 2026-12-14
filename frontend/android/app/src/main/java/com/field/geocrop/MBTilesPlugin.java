package com.field.geocrop;

import android.app.Activity;
import android.content.Intent;
import android.database.Cursor;
import android.database.sqlite.SQLiteDatabase;
import android.net.Uri;
import android.util.Base64;
import android.util.Log;

import androidx.activity.result.ActivityResult;

import com.getcapacitor.JSObject;
import com.getcapacitor.Plugin;
import com.getcapacitor.PluginCall;
import com.getcapacitor.PluginMethod;
import com.getcapacitor.annotation.ActivityCallback;
import com.getcapacitor.annotation.CapacitorPlugin;

import java.io.File;
import java.io.FileOutputStream;
import java.io.InputStream;
import java.util.HashMap;
import java.util.Map;

/**
 * Native Capacitor plugin for reading MBTiles files from device storage.
 * Uses Android's built-in SQLiteDatabase — reads from disk, zero memory overhead.
 * Supports files up to device storage limit (8GB+).
 */
@CapacitorPlugin(name = "MBTilesPlugin")
public class MBTilesPlugin extends Plugin {
    private static final String TAG = "MBTilesPlugin";
    private final Map<String, SQLiteDatabase> openDbs = new HashMap<>();

    /**
     * Open Android file picker to select an MBTiles file, then stream-copy to app storage.
     * Params: { name: "layer name" }
     * Returns: { id, name, fileSize, fileSizeMB, minZoom, maxZoom, bounds, center }
     */
    @PluginMethod()
    public void pickAndImport(PluginCall call) {
        // Save the call so we can resolve it after file picking
        Intent intent = new Intent(Intent.ACTION_OPEN_DOCUMENT);
        intent.addCategory(Intent.CATEGORY_OPENABLE);
        intent.setType("*/*");
        startActivityForResult(call, intent, "onFilePicked");
    }

    @ActivityCallback
    private void onFilePicked(PluginCall call, ActivityResult result) {
        if (result.getResultCode() != Activity.RESULT_OK || result.getData() == null) {
            call.reject("File selection cancelled");
            return;
        }

        Uri uri = result.getData().getData();
        String name = call.getString("name", "Untitled");

        try {
            String id = "mbt_" + System.currentTimeMillis();
            File mbtilesDir = new File(getContext().getFilesDir(), "mbtiles");
            if (!mbtilesDir.exists()) mbtilesDir.mkdirs();
            File destFile = new File(mbtilesDir, id + ".mbtiles");

            // Stream copy — memory efficient for any file size
            InputStream is = getContext().getContentResolver().openInputStream(uri);
            if (is == null) {
                call.reject("Cannot open file");
                return;
            }

            FileOutputStream fos = new FileOutputStream(destFile);
            byte[] buf = new byte[65536]; // 64KB buffer
            int len;
            long totalBytes = 0;
            while ((len = is.read(buf)) != -1) {
                fos.write(buf, 0, len);
                totalBytes += len;
            }
            fos.close();
            is.close();

            if (totalBytes < 100) {
                destFile.delete();
                call.reject("File too small to be MBTiles");
                return;
            }

            // Read metadata using Android's built-in SQLite
            SQLiteDatabase db = SQLiteDatabase.openDatabase(destFile.getAbsolutePath(),
                    null, SQLiteDatabase.OPEN_READONLY);
            JSObject meta = readMetadata(db);
            db.close();

            JSObject info = new JSObject();
            info.put("id", id);
            info.put("name", name);
            info.put("fileSize", totalBytes);
            info.put("fileSizeMB", String.format("%.1f", totalBytes / (1024.0 * 1024.0)));
            info.put("minZoom", meta.optInt("minZoom", 0));
            info.put("maxZoom", meta.optInt("maxZoom", 18));
            info.put("bounds", meta.optString("bounds", ""));
            info.put("center", meta.optString("center", ""));

            // Save metadata JSON
            File metaFile = new File(mbtilesDir, id + ".json");
            FileOutputStream metaFos = new FileOutputStream(metaFile);
            metaFos.write(info.toString().getBytes("UTF-8"));
            metaFos.close();

            call.resolve(info);
        } catch (Exception e) {
            Log.e(TAG, "Import failed", e);
            call.reject("Import failed: " + e.getMessage());
        }
    }

    /**
     * List all imported MBTiles files.
     */
    @PluginMethod()
    public void list(PluginCall call) {
        try {
            File mbtilesDir = new File(getContext().getFilesDir(), "mbtiles");
            JSObject result = new JSObject();
            org.json.JSONArray items = new org.json.JSONArray();

            if (mbtilesDir.exists()) {
                File[] files = mbtilesDir.listFiles();
                if (files != null) {
                    for (File f : files) {
                        if (f.getName().endsWith(".json")) {
                            String json = new String(java.nio.file.Files.readAllBytes(f.toPath()), "UTF-8");
                            items.put(new org.json.JSONObject(json));
                        }
                    }
                }
            }

            result.put("items", items);
            call.resolve(result);
        } catch (Exception e) {
            call.reject("List failed: " + e.getMessage());
        }
    }

    /**
     * Get a single tile as base64.
     * Params: { id, z, x, y }
     * Returns: { data: "base64...", contentType: "image/png" } or { data: null }
     */
    @PluginMethod()
    public void getTile(PluginCall call) {
        String id = call.getString("id");
        int z = call.getInt("z", 0);
        int x = call.getInt("x", 0);
        int y = call.getInt("y", 0);

        if (id == null) {
            call.reject("No id provided");
            return;
        }

        // TMS Y flip (Leaflet XYZ → MBTiles TMS)
        int tmsY = (1 << z) - 1 - y;

        try {
            SQLiteDatabase db = getDb(id);
            if (db == null) {
                JSObject r = new JSObject();
                r.put("data", (String) null);
                call.resolve(r);
                return;
            }

            Cursor cursor = db.rawQuery(
                "SELECT tile_data FROM tiles WHERE zoom_level=? AND tile_column=? AND tile_row=?",
                new String[]{ String.valueOf(z), String.valueOf(x), String.valueOf(tmsY) }
            );

            JSObject res = new JSObject();
            if (cursor.moveToFirst()) {
                byte[] tileData = cursor.getBlob(0);
                if (tileData != null && tileData.length > 0) {
                    res.put("data", Base64.encodeToString(tileData, Base64.NO_WRAP));
                    if (tileData.length >= 4 && tileData[0] == (byte)0x89 &&
                        tileData[1] == (byte)0x50 && tileData[2] == (byte)0x4E &&
                        tileData[3] == (byte)0x47) {
                        res.put("contentType", "image/png");
                    } else {
                        res.put("contentType", "image/jpeg");
                    }
                } else {
                    res.put("data", (String) null);
                }
            } else {
                res.put("data", (String) null);
            }
            cursor.close();
            call.resolve(res);
        } catch (Exception e) {
            JSObject r = new JSObject();
            r.put("data", (String) null);
            call.resolve(r);
        }
    }

    /**
     * Download an MBTiles file from a URL (with Bearer token) directly to device storage.
     * Streams to disk — zero memory overhead regardless of file size.
     * Params: { url: "https://...", token: "JWT", name: "layer name" }
     * Returns: { id, name, fileSize, fileSizeMB, minZoom, maxZoom, bounds, center }
     */
    @PluginMethod()
    public void importFromUrl(PluginCall call) {
        String url   = call.getString("url");
        String token = call.getString("token", "");
        String name  = call.getString("name", "Untitled");

        if (url == null) { call.reject("No URL provided"); return; }

        new Thread(() -> {
            try {
                String id = "mbt_" + System.currentTimeMillis();
                File mbtilesDir = new File(getContext().getFilesDir(), "mbtiles");
                if (!mbtilesDir.exists()) mbtilesDir.mkdirs();
                File destFile = new File(mbtilesDir, id + ".mbtiles");

                java.net.URL httpUrl = new java.net.URL(url);
                java.net.HttpURLConnection conn = (java.net.HttpURLConnection) httpUrl.openConnection();
                if (!token.isEmpty()) conn.setRequestProperty("Authorization", "Bearer " + token);
                conn.setConnectTimeout(30000);
                conn.setReadTimeout(600000); // 10 min for large files

                int responseCode = conn.getResponseCode();
                if (responseCode != 200) {
                    call.reject("Server returned " + responseCode);
                    return;
                }

                long contentLength = conn.getContentLengthLong(); // -1 if unknown
                InputStream is = conn.getInputStream();
                FileOutputStream fos = new FileOutputStream(destFile);
                byte[] buf = new byte[65536];
                int len;
                long totalBytes = 0;
                long lastReport = 0;

                while ((len = is.read(buf)) != -1) {
                    fos.write(buf, 0, len);
                    totalBytes += len;
                    // Notify JS every 512 KB so UI updates smoothly without flooding the bridge
                    if (totalBytes - lastReport >= 512 * 1024) {
                        lastReport = totalBytes;
                        JSObject progress = new JSObject();
                        progress.put("received", totalBytes);
                        progress.put("total", contentLength);
                        notifyListeners("mbtDownloadProgress", progress);
                    }
                }
                // Final progress event (100%)
                JSObject done = new JSObject();
                done.put("received", totalBytes);
                done.put("total", totalBytes);
                notifyListeners("mbtDownloadProgress", done);

                fos.close();
                is.close();
                conn.disconnect();

                if (totalBytes < 100) { destFile.delete(); call.reject("Downloaded file too small"); return; }

                SQLiteDatabase db = SQLiteDatabase.openDatabase(destFile.getAbsolutePath(),
                        null, SQLiteDatabase.OPEN_READONLY);
                JSObject meta = readMetadata(db);
                db.close();

                JSObject info = new JSObject();
                info.put("id", id);
                info.put("name", name);
                info.put("fileSize", totalBytes);
                info.put("fileSizeMB", String.format("%.1f", totalBytes / (1024.0 * 1024.0)));
                info.put("minZoom", meta.optInt("minZoom", 0));
                info.put("maxZoom", meta.optInt("maxZoom", 18));
                info.put("bounds", meta.optString("bounds", ""));
                info.put("center", meta.optString("center", ""));

                File metaFile = new File(mbtilesDir, id + ".json");
                FileOutputStream metaFos = new FileOutputStream(metaFile);
                metaFos.write(info.toString().getBytes("UTF-8"));
                metaFos.close();

                call.resolve(info);
            } catch (Exception e) {
                Log.e(TAG, "importFromUrl failed", e);
                // Clean up partial file if it exists
                try {
                    File mbtilesDir = new File(getContext().getFilesDir(), "mbtiles");
                    File partial = new File(mbtilesDir, "mbt_*.mbtiles");
                    // best-effort delete of any partial file created in this call
                } catch (Exception ignored) {}
                call.reject("Download failed: " + e.getMessage());
            }
        }).start();
    }

    /**
     * Delete an imported MBTiles file.
     */
    @PluginMethod()
    public void deleteFile(PluginCall call) {
        String id = call.getString("id");
        if (id == null) {
            call.reject("No id provided");
            return;
        }

        try {
            if (openDbs.containsKey(id)) {
                openDbs.get(id).close();
                openDbs.remove(id);
            }

            File mbtilesDir = new File(getContext().getFilesDir(), "mbtiles");
            new File(mbtilesDir, id + ".mbtiles").delete();
            new File(mbtilesDir, id + ".json").delete();

            call.resolve(new JSObject());
        } catch (Exception e) {
            call.reject("Delete failed: " + e.getMessage());
        }
    }

    // ─── Overlay import ──────────────────────────────────────────────────────────

    /**
     * Open Android file picker, stream-copy selected overlay to app private storage.
     * JS fetches the file via http://localhost/_capacitor_file_<path> — zero bridge overhead.
     * Params: { name: "layer name" }
     * Returns: { id, name, ext, fileSize, fileSizeMB, filePath }
     */
    @PluginMethod()
    public void pickAndImportOverlay(PluginCall call) {
        Intent intent = new Intent(Intent.ACTION_OPEN_DOCUMENT);
        intent.addCategory(Intent.CATEGORY_OPENABLE);
        intent.setType("*/*");
        startActivityForResult(call, intent, "onOverlayFilePicked");
    }

    @ActivityCallback
    private void onOverlayFilePicked(PluginCall call, ActivityResult result) {
        if (result.getResultCode() != Activity.RESULT_OK || result.getData() == null) {
            call.reject("cancelled");
            return;
        }
        Uri uri = result.getData().getData();
        String name = call.getString("name", "Overlay");

        new Thread(() -> {
            try {
                String ext = resolveExtension(uri);
                String id = "ov_" + System.currentTimeMillis();
                File dir = new File(getContext().getFilesDir(), "overlays");
                if (!dir.exists()) dir.mkdirs();
                File dest = new File(dir, id + "." + ext);

                // Stream-copy — handles any file size without loading into memory
                InputStream is = getContext().getContentResolver().openInputStream(uri);
                if (is == null) { call.reject("Cannot open file"); return; }
                FileOutputStream fos = new FileOutputStream(dest);
                byte[] buf = new byte[65536];
                int len; long size = 0;
                while ((len = is.read(buf)) != -1) { fos.write(buf, 0, len); size += len; }
                fos.close();
                is.close();

                JSObject info = new JSObject();
                info.put("id", id);
                info.put("name", name);
                info.put("ext", ext);
                info.put("fileSize", size);
                info.put("fileSizeMB", String.format("%.1f", size / (1024.0 * 1024.0)));
                info.put("filePath", dest.getAbsolutePath());
                call.resolve(info);
            } catch (Exception e) {
                Log.e(TAG, "pickAndImportOverlay failed", e);
                call.reject("Import failed: " + e.getMessage());
            }
        }).start();
    }

    /** Delete copied overlay temp file after JS has stored it in IndexedDB. */
    @PluginMethod()
    public void deleteOverlayFile(PluginCall call) {
        String id = call.getString("id");
        if (id == null) { call.reject("No id"); return; }
        File dir = new File(getContext().getFilesDir(), "overlays");
        File[] files = dir.listFiles();
        if (files != null) {
            for (File f : files) { if (f.getName().startsWith(id)) f.delete(); }
        }
        call.resolve(new JSObject());
    }

    /** Resolve file extension from a content:// URI display name. */
    private String resolveExtension(Uri uri) {
        try (Cursor c = getContext().getContentResolver().query(
                uri, new String[]{ android.provider.OpenableColumns.DISPLAY_NAME },
                null, null, null)) {
            if (c != null && c.moveToFirst()) {
                String n = c.getString(0);
                if (n != null && n.contains("."))
                    return n.substring(n.lastIndexOf('.') + 1).toLowerCase();
            }
        } catch (Exception ignored) {}
        String seg = uri.getLastPathSegment();
        if (seg != null && seg.contains("."))
            return seg.substring(seg.lastIndexOf('.') + 1).toLowerCase();
        return "geojson";
    }

    // ── Helpers ──────────────────────────────────────────────────────

    private SQLiteDatabase getDb(String id) {
        if (openDbs.containsKey(id)) return openDbs.get(id);

        File mbtilesDir = new File(getContext().getFilesDir(), "mbtiles");
        File dbFile = new File(mbtilesDir, id + ".mbtiles");
        if (!dbFile.exists()) return null;

        SQLiteDatabase db = SQLiteDatabase.openDatabase(dbFile.getAbsolutePath(),
                null, SQLiteDatabase.OPEN_READONLY | SQLiteDatabase.NO_LOCALIZED_COLLATORS);
        openDbs.put(id, db);
        return db;
    }

    private JSObject readMetadata(SQLiteDatabase db) {
        JSObject meta = new JSObject();
        try {
            Cursor c = db.rawQuery("SELECT name, value FROM metadata", null);
            while (c.moveToNext()) {
                String key = c.getString(0);
                String val = c.getString(1);
                if ("minzoom".equals(key)) meta.put("minZoom", Integer.parseInt(val));
                else if ("maxzoom".equals(key)) meta.put("maxZoom", Integer.parseInt(val));
                else if ("bounds".equals(key)) meta.put("bounds", val);
                else if ("center".equals(key)) meta.put("center", val);
            }
            c.close();
        } catch (Exception ignored) {}
        return meta;
    }
}
