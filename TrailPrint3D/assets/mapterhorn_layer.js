// The map's "Satellite" background: Mapterhorn's satellite pictures, free to
// use without a key. Loaded right before map_init.js, which adds it to its list.
// Tiles are 512 px WebP. Most of the world ends at zoom 12 or 13 (Sentinel-2,
// about 10 m per pixel), Switzerland goes on to 18 (aerial photos). Where a
// tile doesn't exist (404), the part of the next coarser one is enlarged, so
// the map never goes empty.
var tp3dMapterhornLayer = (function () {
    var URL_BASE = 'https://tiles.mapterhorn.com/imagery/';
    // Below this the whole world has tiles; the first level only some places have is asked first.
    var WORLD_ZOOM = 13;
    var KEEP = 80;
    var tiles = new Map(); // "z/x/y" -> Promise of an ImageBitmap, or null where there is none

    function load(z, x, y) {
        var key = z + '/' + x + '/' + y;
        var hit = tiles.get(key);
        if (hit) {
            tiles.delete(key);
            tiles.set(key, hit);
            return hit;
        }
        var got = fetch(URL_BASE + key + '.webp').then(function (r) {
            if (r.status === 404) return null;
            if (!r.ok) throw new Error('Mapterhorn ' + r.status);
            return r.blob().then(function (b) { return createImageBitmap(b); });
        });
        // A failed connection is not a missing tile: ask again next time.
        got.catch(function () { tiles.delete(key); });
        tiles.set(key, got);
        if (tiles.size > KEEP) tiles.delete(tiles.keys().next().value);
        return got;
    }

    // The finest existing tile at or above zoom "from" that covers z/x/y.
    function finest(z, x, y, from) {
        var up = z - from;
        return load(from, x >> up, y >> up).then(function (image) {
            if (image) return { image: image, up: up };
            if (from === 0) return null;
            return finest(z, x, y, from - 1);
        });
    }

    function find(z, x, y) {
        if (z <= WORLD_ZOOM + 1) return finest(z, x, y, z);
        // Without a tile one level below the world's, there is nothing deeper either.
        return load(WORLD_ZOOM + 1, x >> (z - WORLD_ZOOM - 1), y >> (z - WORLD_ZOOM - 1)).then(function (image) {
            return finest(z, x, y, image ? z : WORLD_ZOOM);
        });
    }

    var Layer = L.GridLayer.extend({
        createTile: function (coords, done) {
            var canvas = L.DomUtil.create('canvas', 'leaflet-tile');
            canvas.width = canvas.height = 512;
            // Leaflet counts zooms for 256 px tiles, so 512 px ones are one lower.
            find(coords.z - 1, coords.x, coords.y).then(function (t) {
                if (t) {
                    var size = t.image.width / Math.pow(2, t.up);
                    var mask = Math.pow(2, t.up) - 1;
                    var ctx = canvas.getContext('2d');
                    ctx.imageSmoothingQuality = 'high';
                    ctx.drawImage(t.image, (coords.x & mask) * size, (coords.y & mask) * size, size, size, 0, 0, 512, 512);
                }
                done(null, canvas);
            }).catch(function (e) { done(e, canvas); });
            return canvas;
        }
    });
    return new Layer({
        tileSize: 512,
        minZoom: 1,
        maxZoom: 18,
        attribution: '<a href="https://mapterhorn.com/attribution" target="_blank" rel="noopener">&copy; Mapterhorn</a> | Contains modified Copernicus Sentinel data | &copy; swisstopo | NASA Blue Marble'
    });
})();
