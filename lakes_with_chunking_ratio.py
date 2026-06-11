# notes
# this script only works optimally if the user splits the shapefile themselves
# prior to running it


# TODO
# exclude shapes with high shoreline complexity, outlier shapes (meandering shapes, canals)
# large lakes
# overlapping buffers -> 1km, 500m; exclude 1km+ buffers

# ===== QGIS (GUI) pipeline WITH TIMING + SMOOTH + SIMPLIFY + CHUNKING =====
# Steps:
#   load lakes -> (optional) smooth -> (optional) simplify
#   -> multi-ring buffer -> per-ID difference (buffers − lakes)
#   -> buffer_difference.shp (all rings)
#   -> select outer ring per Hylak_id -> dissolve by Hylak_id
#   -> width/height on dissolved outer rings -> centroids -> wedges
#   -> per-ID intersections: each wedge ∩ original buffer_difference -> buffer_<WEDGE>.shp
#
# This version supports:
#   - Chunking a huge input by Hylak_id based on vertex counts
#   - Optional percentage-based chunk sizing (e.g. 0.5% of total vertices per chunk)
#   - Configurable wedge specs (e.g., 16 wedges: N90/E90/... + N45/E45/...)
#   - Merging buffer_<WEDGE>_chunk_XXX.shp across chunks into one layer per wedge
#   - Cleaning + splitting merged outputs by distance (e.g., N45_500m.shp, N45_1000m.shp, ...)
#   - Dropping unwanted attribute columns before any preprocessing
#
# =============================================================================
# ========================= USER-ADJUSTABLE SETTINGS ==========================
# =============================================================================

import os

# Path to the input lakes shapefile (polygons).
# - Must contain the ID field specified by `id_field` below.
# - IMPORTANT: Buffer distances are interpreted in the units of the layer CRS
#   (meters if projected; degrees if lat/long).
in_path = "/HydroLakes 2/HLakes_GT1km_fix.shp"

# All outputs go into a single folder next to the input file:
#   <in_path directory>/<output_folder_name>/
output_folder_name = "outputs"

# Optional: a prefix used in output filenames.
# - Default uses the input file name (without .shp)
# - Helpful if you run multiple datasets in the same folder.
run_prefix = os.path.splitext(os.path.basename(in_path))[0]

# Root output directory (created automatically)
input_dir = os.path.dirname(in_path)
out_root_dir = os.path.join(input_dir, output_folder_name)
os.makedirs(out_root_dir, exist_ok=True)

# Output: centroids of dissolved outer ring polygons (one centroid per Hylak_id).
# - Used to generate wedge buffers.
centroids_out_path = os.path.join(out_root_dir, f"{run_prefix}_centroids.shp")
centroids_name = "centroids"  # layer name shown inside QGIS

wedges_out_dir = None  # None => auto "<out_root_dir>/wedges"

# Output for the raw multi-ring buffers (before difference).
mrb_out_path = os.path.join(out_root_dir, f"{run_prefix}_multiring_buffer.shp")

# Output: buffer_difference.shp (buffers minus lakes), across ALL rings.
diff_out_path = os.path.join(out_root_dir, f"{run_prefix}_buffer_difference.shp")

# Directory for per-wedge intersection outputs (each wedge ∩ buffer_difference).
# - If None, defaults to: <out_root_dir>/buffers
# - In chunk mode, each chunk writes to its own chunk_dir/buffers anyway.
intersections_out_dir = None  # None => auto "<out_root_dir>/buffers"

# Root folder where chunk subfolders are created (only used if chunking is enabled).
# Example structure:
#   <out_root_dir>/chunk_runs/chunk_001/
#   <out_root_dir>/chunk_runs/chunk_002/
chunk_out_root_dir = os.path.join(out_root_dir, "chunk_runs")

# ---------------------------------------------------------------------------
# CHUNKING (FOR HUGE INPUT SHAPEFILE)
# ---------------------------------------------------------------------------

# If True: split the input by Hylak_id into “chunks” and process each separately.
# Use this when the input is too large for QGIS to process in one run.
use_chunking = True

# If True, ignore target_vertices_per_chunk and instead default to using
# 0.5% of the total vertices per chunk.
chunking_default = True

# Percentage of total vertices you want in each chunk.
# Example:
#   0.5  = each chunk targets ~0.5% of all vertices
#   1.0  = each chunk targets ~1.0% of all vertices
#   5.0  = each chunk targets ~5.0% of all vertices
#
# Valid range: 0.0 to 100.0
# - If chunking_default = True, this value is ignored and 0.5 is used.
# - If chunking_default = False and this value > 0.0, the script will compute
#   target_vertices_per_chunk from this percentage.
# - If chunking_default = False and this value <= 0.0, the script falls back to
#   target_vertices_per_chunk below.
chunking_ratio = 0.0

# Approximate geometry “budget” per chunk, in number of vertices.
# Used only when:
#   chunking_default = False
#   and chunking_ratio <= 0.0
target_vertices_per_chunk = 15000

# Optional cap on the number of chunks (None = no cap).
max_chunks = None

# ---------------------------------------------------------------------------
# DIFFERENCE + ID FIELD SETTINGS
# ---------------------------------------------------------------------------

# The unique ID field used to group/loop over lakes (must exist in the input shapefile)
id_field = "Hylak_id"

# Fix geometries before expensive geometric ops (difference/intersection).
# - True  = more robust, slower (recommended for real-world data).
# - False = faster, but may fail/crash if there are invalid polygons.
run_fix_geometries = True

# Centroid placement:
# - False uses "Centroids" algorithm (fast).
# - True uses "Point on surface" (guaranteed inside polygon, slower).
# Use True if you see wedge buffers being placed strangely due to centroids outside
# concave polygons; otherwise keep False.
use_point_on_surface = False

# ---------------------------------------------------------------------------
# MULTI-RING BUFFER SETTINGS
# ---------------------------------------------------------------------------

# Number of buffer rings to generate.
# Example: 4 rings means distances [500, 1000, 1500, 2000] when mrb_distance=500.
mrb_rings = 4

# Width of each ring (in the units of the layer CRS).
# If CRS is meters: 500 means 500 m.
mrb_distance = 500

# ---------------------------------------------------------------------------
# WEDGE SETTINGS
# ---------------------------------------------------------------------------

# Each tuple: (name, azimuth_degrees, width_degrees)
WEDGE_SPECS = [
    # 90-degree wedges (8 directions)
    ("N90", 0, 90),
    ("NE90", 45, 90),
    ("E90", 90, 90),
    ("SE90", 135, 90),
    ("S90", 180, 90),
    ("SW90", 225, 90),
    ("W90", 270, 90),
    ("NW90", 315, 90),
    # 45-degree wedges (8 directions)
    ("N45", 0, 45),
    ("NE45", 45, 45),
    ("E45", 90, 45),
    ("SE45", 135, 45),
    ("S45", 180, 45),
    ("SW45", 225, 45),
    ("W45", 270, 45),
    ("NW45", 315, 45),
]

# ---------------------------------------------------------------------------
# ATTRIBUTE TABLE CLEANUP (INPUT)
# ---------------------------------------------------------------------------

# Columns to delete immediately after loading the lakes layer.
# Notes:
# - If a listed field doesn’t exist, it’s skipped silently.
# - The ID field (`id_field`) is always protected and will NOT be deleted.
delete_columns = [
    "Lake_type",
    "Grand_id",
    "Lake_area",
    "Shore_len",
    "Shore_dev",
    "Vol_total",
    "Vol_res",
    "Vol_src",
    "Depth_avg",
    "Dis_avg",
    "Res_time",
    "Elevation",
    "Slope_100",
    "Wshd_area",
    "Pour_long",
    "Pour_lat",
]

# ---------------------------------------------------------------------------
# OPTIONAL PREPROCESSING: SMOOTHING
# ---------------------------------------------------------------------------

# Smoothing reduces jagged/complex shorelines before buffering/intersection.
# Tradeoff: smoother shapes (and often faster ops), but less detail.
use_smooth = True

# Number of smoothing iterations.
# Typical: 1–3 (light), 4–6 (moderate), 7+ (heavy; can distort shorelines).
smooth_iterations = 3

# Smoothing offset factor (dimensionless; NOT map units).
# Typical: 0.25–0.75
# - 0.25: light effect
# - 0.5 : medium (good default)
# - 0.75: stronger smoothing
smooth_offset = 0.5

# Maximum angle to smooth (degrees).
# Typical: 180 (default). Lower values smooth fewer corners.
smooth_max_angle = 180

# ---------------------------------------------------------------------------
# OPTIONAL PREPROCESSING: SIMPLIFICATION
# ---------------------------------------------------------------------------

# Simplification reduces vertex count to speed up geometry operations.
# Tradeoff: faster runtime but less shoreline detail.
use_simplify = True

# Simplify tolerance in the INPUT LAYER CRS UNITS.
# If CRS is meters:
# - 10–50:  mild simplification (keeps lots of detail)
# - 50–150: moderate (often a good tradeoff)
# - 200+:   aggressive (can “blob” shapes noticeably; increases overall runtime)
simplify_tolerance = 100

# ---------------------------------------------------------------------------
# POST-MERGE BEHAVIOR
# ---------------------------------------------------------------------------

# After merging buffers into combined/<WEDGE>.shp, the script splits them into
# combined/<WEDGE>_<distance>m.shp.
# - False: deletes the intermediate combined/<WEDGE>.shp after splitting
# - True : keeps both the split files and the unsplit combined file
KEEP_UNSPLIT_COMBINED = False

# =============================================================================
# ============================== END USER SETTINGS =============================
# =============================================================================


# -----------------------------------------------------------------------------------------------

import time
import math
from qgis.PyQt.QtCore import QVariant
from qgis.core import (
    QgsProject,
    QgsVectorLayer,
    QgsVectorFileWriter,
    QgsProperty,
    QgsField,
    edit,
)
import processing
from processing.core.Processing import Processing

# ---------- utility helpers ----------


def ensure_processing_initialized():
    try:
        Processing.initialize()
    except Exception:
        pass


def layer_name_from_path(path: str) -> str:
    if "|layername=" in path:
        return path.split("|layername=")[-1]
    base = os.path.basename(path)
    name, _ = os.path.splitext(base)
    return name


def get_or_load_layer(path: str, display_name: str = None) -> QgsVectorLayer:
    proj = QgsProject.instance()
    want_name = display_name or layer_name_from_path(path)
    existing = proj.mapLayersByName(want_name)
    if existing:
        return existing[0]
    vl = QgsVectorLayer(path, want_name, "ogr")
    if not vl.isValid():
        raise RuntimeError(f"Failed to load layer: {path}")
    proj.addMapLayer(vl)
    return vl


def delete_shapefile(path: str):
    if os.path.exists(path):
        QgsVectorFileWriter.deleteShapeFile(path)


def add_output_to_project(path: str, name: str) -> QgsVectorLayer:
    vl = QgsVectorLayer(path, name, "ogr")
    if not vl.isValid():
        raise RuntimeError(f"Output layer failed to load: {path}")
    QgsProject.instance().addMapLayer(vl)
    return vl


def remove_layer_from_project(layer):
    """
    Remove a layer from the QGIS project (if present).
    Accepts a QgsVectorLayer object or a layer ID string.
    """
    if layer is None:
        return
    proj = QgsProject.instance()
    if isinstance(layer, QgsVectorLayer):
        lid = layer.id()
    else:
        lid = str(layer)
    if lid in proj.mapLayers():
        proj.removeMapLayer(lid)


def remove_layers_in_chunk_dir(chunk_dir):
    """
    Remove any layers whose data source lives inside the given chunk_dir.
    This catches lakes_chunk_XXX, chunk_input_XXX, and all other chunk layers.
    """
    proj = QgsProject.instance()
    prefix = os.path.abspath(chunk_dir)
    for lyr in list(proj.mapLayers().values()):
        try:
            src = lyr.source()
        except Exception:
            continue
        if not src:
            continue
        base_src = os.path.abspath(src.split("|")[0])
        if base_src.startswith(prefix):
            proj.removeMapLayer(lyr.id())


# ---------- geometry / attribute helpers ----------


def simplify_layer(input_layer, tolerance, method=0):
    return processing.run(
        "native:simplifygeometries",
        {
            "INPUT": input_layer,
            "METHOD": method,
            "TOLERANCE": tolerance,
            "OUTPUT": "memory:",
        },
    )["OUTPUT"]


def smooth_layer(input_layer, iterations, offset, max_angle):
    return processing.run(
        "native:smoothgeometry",
        {
            "INPUT": input_layer,
            "ITERATIONS": iterations,
            "OFFSET": offset,
            "MAX_ANGLE": max_angle,
            "OUTPUT": "memory:",
        },
    )["OUTPUT"]


def delete_columns_from_layer(layer, col_names, protected=None):
    """
    Delete the given columns from a layer (if they exist).
    'protected' is a set/list of column names that must NOT be deleted.
    """
    protected = set(protected or [])
    fields = layer.fields()
    provider = layer.dataProvider()

    idxs = []
    removed = []
    for name in col_names:
        if name in protected:
            continue
        idx = fields.indexFromName(name)
        if idx != -1:
            idxs.append(idx)
            removed.append(name)

    if not idxs:
        return

    provider.deleteAttributes(idxs)
    layer.updateFields()


def keep_only_columns(layer, keep_names):
    """
    Drop every column not in keep_names (if present).
    """
    existing = [f.name() for f in layer.fields()]
    keep_set = set([k for k in keep_names if k in existing])
    to_drop = [n for n in existing if n not in keep_set]
    delete_columns_from_layer(layer, to_drop, protected=[])


def rename_field(layer, old_name, new_name):
    """
    Rename a field (if it exists and target name doesn't already exist).
    """
    fields = layer.fields()
    old_idx = fields.indexFromName(old_name)
    if old_idx == -1:
        return
    if fields.indexFromName(new_name) != -1:
        return
    with edit(layer):
        layer.renameAttribute(old_idx, new_name)
    layer.updateFields()


def make_multiring_constant_buffer(
    input_layer_or_path, rings, distance, out_path, layer_name=None
):
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    delete_shapefile(out_path)
    result = processing.run(
        "native:multiringconstantbuffer",
        {
            "INPUT": input_layer_or_path,
            "RINGS": rings,
            "DISTANCE": distance,
            "OUTPUT": out_path,
        },
    )
    name = layer_name or layer_name_from_path(out_path)
    lyr = add_output_to_project(result["OUTPUT"], name)
    return lyr, result["OUTPUT"]


def unique_values(layer: QgsVectorLayer, field_name: str):
    idx = layer.fields().indexFromName(field_name)
    if idx == -1:
        raise RuntimeError(f"Field '{field_name}' not found on layer '{layer.name()}'")
    vals = set()
    for f in layer.getFeatures():
        v = f.attribute(idx)
        if v is not None:
            vals.add(v)
    return sorted(vals)


def extract_by_attribute(layer_or_path, field, value):
    res = processing.run(
        "native:extractbyattribute",
        {
            "INPUT": layer_or_path,
            "FIELD": field,
            "OPERATOR": 0,  # "="
            "VALUE": value,
            "OUTPUT": "memory:",
        },
    )
    return res["OUTPUT"]


def fix_geoms(layer_or_path):
    res = processing.run(
        "native:fixgeometries", {"INPUT": layer_or_path, "OUTPUT": "memory:"}
    )
    return res["OUTPUT"]


def difference_by_id(lakes_layer, buffers_layer, id_field, out_path, run_fix=True):
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    delete_shapefile(out_path)

    ids = unique_values(lakes_layer, id_field)
    if not ids:
        raise RuntimeError(f"No values found for '{id_field}' on lakes layer.")

    partials = []
    for v in ids:
        sub_lakes = extract_by_attribute(lakes_layer, id_field, v)
        sub_buffer = extract_by_attribute(buffers_layer, id_field, v)
        if sub_lakes.featureCount() == 0 or sub_buffer.featureCount() == 0:
            continue

        L = fix_geoms(sub_lakes) if run_fix else sub_lakes
        B = fix_geoms(sub_buffer) if run_fix else sub_buffer

        diff = processing.run(
            "native:difference", {"INPUT": B, "OVERLAY": L, "OUTPUT": "memory:"}
        )["OUTPUT"]
        if diff and diff.featureCount() > 0:
            partials.append(diff)

    if not partials:
        raise RuntimeError("No difference results produced; check your data/IDs.")

    merged = processing.run(
        "native:mergevectorlayers", {"LAYERS": partials, "OUTPUT": out_path}
    )["OUTPUT"]

    lyr = add_output_to_project(merged, "buffer_difference")
    delete_columns_from_layer(lyr, ["layer", "layer_2"], protected=[id_field])
    return lyr, merged


def select_outer_rings(diff_layer, id_field, distance_field="distance"):
    expr = f'"{distance_field}" = maximum("{distance_field}", group_by:="{id_field}")'
    return processing.run(
        "native:extractbyexpression",
        {"INPUT": diff_layer, "EXPRESSION": expr, "OUTPUT": "memory:"},
    )["OUTPUT"]


def dissolve_by_id_memory(layer_or_path, id_field):
    return processing.run(
        "native:dissolve",
        {"INPUT": layer_or_path, "FIELD": [id_field], "OUTPUT": "memory:"},
    )["OUTPUT"]


def ensure_width_height_fields(
    layer: QgsVectorLayer, width_name="width", height_name="height"
):
    provider = layer.dataProvider()
    fields = layer.fields()
    w_idx = fields.indexFromName(width_name)
    h_idx = fields.indexFromName(height_name)

    new_fields = []
    if w_idx == -1:
        new_fields.append(QgsField(width_name, QVariant.Double, len=20, prec=6))
    if h_idx == -1:
        new_fields.append(QgsField(height_name, QVariant.Double, len=20, prec=6))
    if new_fields:
        provider.addAttributes(new_fields)
        layer.updateFields()
        fields = layer.fields()
        w_idx = fields.indexFromName(width_name)
        h_idx = fields.indexFromName(height_name)

    with edit(layer):
        for f in layer.getFeatures():
            geom = f.geometry()
            if not geom or geom.isEmpty():
                layer.changeAttributeValue(f.id(), w_idx, None)
                layer.changeAttributeValue(f.id(), h_idx, None)
                continue
            rect = geom.boundingBox()
            layer.changeAttributeValue(f.id(), w_idx, float(rect.width()))
            layer.changeAttributeValue(f.id(), h_idx, float(rect.height()))


def make_centroids(input_layer_or_path, out_path, out_name, use_pos=False):
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    delete_shapefile(out_path)
    algo_id = "native:pointonsurface" if use_pos else "native:centroids"
    result = processing.run(
        algo_id, {"INPUT": input_layer_or_path, "ALL_PARTS": False, "OUTPUT": out_path}
    )
    lyr = add_output_to_project(result["OUTPUT"], out_name)
    return lyr, result["OUTPUT"]


def has_fields(vl: QgsVectorLayer, fields):
    names = {f.name() for f in vl.fields()}
    return all(f in names for f in fields)


def make_wedges(input_layer, out_dir):
    os.makedirs(out_dir, exist_ok=True)
    if not has_fields(input_layer, ["height", "width"]):
        raise RuntimeError("Wedge input is missing 'height'/'width' fields.")
    outer_prop = QgsProperty.fromExpression('array_max(array("height","width"))')

    created = []
    for name, azimuth, width_deg in WEDGE_SPECS:
        out_path = os.path.join(out_dir, f"{name}.shp")
        delete_shapefile(out_path)
        result = processing.run(
            "native:wedgebuffers",
            {
                "INPUT": input_layer,
                "AZIMUTH": azimuth,
                "WIDTH": width_deg,
                "OUTER_RADIUS": outer_prop,
                "INNER_RADIUS": 0,
                "OUTPUT": out_path,
            },
        )
        lyr = add_output_to_project(result["OUTPUT"], name)
        created.append((name, lyr, result["OUTPUT"]))
    return created


def intersection_by_id(
    input_layer_or_path,
    overlay_layer_or_path,
    id_field,
    out_path,
    layer_name=None,
    run_fix=True,
):
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    delete_shapefile(out_path)

    input_layer = (
        get_or_load_layer(input_layer_or_path)
        if isinstance(input_layer_or_path, str)
        else input_layer_or_path
    )
    overlay_layer = (
        get_or_load_layer(overlay_layer_or_path)
        if isinstance(overlay_layer_or_path, str)
        else overlay_layer_or_path
    )

    ids = unique_values(input_layer, id_field)
    if not ids:
        raise RuntimeError(
            f"No values found for '{id_field}' on input layer for intersections."
        )

    partials = []
    for i, v in enumerate(ids, start=1):
        sub_in = extract_by_attribute(input_layer, id_field, v)
        sub_ov = extract_by_attribute(overlay_layer, id_field, v)
        if sub_in.featureCount() == 0 or sub_ov.featureCount() == 0:
            continue

        I = fix_geoms(sub_in) if run_fix else sub_in
        O = fix_geoms(sub_ov) if run_fix else sub_ov

        out_mem = processing.run(
            "native:intersection",
            {
                "INPUT": I,
                "OVERLAY": O,
                "INPUT_FIELDS_PREFIX": "",
                "OVERLAY_FIELDS_PREFIX": "",
                "OUTPUT": "memory:",
            },
        )["OUTPUT"]

        if out_mem and out_mem.featureCount() > 0:
            partials.append(out_mem)

    if not partials:
        raise RuntimeError("No intersection results produced; check your data/IDs.")

    merged = processing.run(
        "native:mergevectorlayers", {"LAYERS": partials, "OUTPUT": out_path}
    )["OUTPUT"]

    name = layer_name or layer_name_from_path(out_path)
    lyr = add_output_to_project(merged, name)

    # strip merge bookkeeping fields from per-chunk buffer outputs
    delete_columns_from_layer(lyr, ["layer", "layer_2", "ringId"], protected=[id_field])

    return lyr, merged


# ---------- chunking helpers ----------


def count_vertices(geom):
    if geom is None or geom.isEmpty():
        return 0
    if geom.type() != 2:
        return sum(1 for _ in geom.vertices())
    if geom.isMultipart():
        mp = geom.asMultiPolygon()
        return sum(len(ring) for poly in mp for ring in poly if ring)
    else:
        p = geom.asPolygon()
        return sum(len(ring) for ring in p if ring)


def build_chunks_by_vertices(
    layer,
    id_field,
    target_vertices_per_chunk=3_000_000,
    max_chunks=None,
    chunking_default=False,
    chunking_ratio=0.0,
):
    idx = layer.fields().indexFromName(id_field)
    if idx == -1:
        raise RuntimeError(f"Field '{id_field}' not found on layer '{layer.name()}'")

    print(
        "[CHUNKING] Scanning features to compute vertex counts (this can take a while on huge layers)..."
    )
    t0 = time.time()

    costs = {}
    feat_counts = {}

    n_total_features = layer.featureCount()
    for i, f in enumerate(layer.getFeatures(), start=1):
        hid = f.attribute(idx)
        if hid is None:
            continue
        vtx = count_vertices(f.geometry())
        costs[hid] = costs.get(hid, 0) + vtx
        feat_counts[hid] = feat_counts.get(hid, 0) + 1

        if (i % 5000) == 0 or i == n_total_features:
            elapsed = time.time() - t0
            print(f"   scanned {i:,}/{n_total_features:,} features ({elapsed:.1f}s)")

    items = sorted(costs.items(), key=lambda kv: kv[1], reverse=True)
    total_vertices = sum(v for _, v in items)
    total_ids = len(items)

    if total_vertices == 0 or total_ids == 0:
        raise RuntimeError(
            "No vertex counts computed; check ID field and geometry validity."
        )

    # -----------------------------------------------------------------------
    # Decide target_vertices_per_chunk
    # -----------------------------------------------------------------------
    effective_ratio = None

    if chunking_default:
        effective_ratio = 0.5
    elif chunking_ratio is not None and 0.0 < chunking_ratio <= 100.0:
        effective_ratio = chunking_ratio
    elif chunking_ratio is not None and (
        chunking_ratio < 0.0 or chunking_ratio > 100.0
    ):
        raise RuntimeError("chunking_ratio must be between 0.0 and 100.0")

    if effective_ratio is not None:
        computed_target = max(1, math.ceil(total_vertices * (effective_ratio / 100.0)))
        target_vertices_per_chunk = computed_target
        print("[CHUNKING] Using percentage-based chunking:")
        print(f"   ratio:                    {effective_ratio}%")
        print(f"   target per chunk:         ~{target_vertices_per_chunk:,} vertices")
    else:
        print("[CHUNKING] Using fixed vertex target:")
        print(f"   target per chunk:         ~{target_vertices_per_chunk:,} vertices")

    n_chunks = max(1, math.ceil(total_vertices / target_vertices_per_chunk))
    if max_chunks is not None:
        n_chunks = min(n_chunks, max_chunks)

    chunk_ids = [[] for _ in range(n_chunks)]
    chunk_load = [0] * n_chunks
    chunk_feat = [0] * n_chunks

    for hid, vtx in items:
        j = min(range(n_chunks), key=lambda k: chunk_load[k])
        chunk_ids[j].append(hid)
        chunk_load[j] += vtx
        chunk_feat[j] += feat_counts.get(hid, 1)

    elapsed = time.time() - t0
    print(f"[CHUNKING] Done in {elapsed:.1f}s")
    print(f"   unique {id_field} values: {total_ids:,}")
    print(f"   total vertices:           {total_vertices:,}")
    print(f"   chunks:                   {n_chunks}")
    for i, (load, fc) in enumerate(zip(chunk_load, chunk_feat), start=1):
        print(
            f"   chunk {i:03d}: ids={len(chunk_ids[i-1]):,}, features≈{fc:,}, vertices={load:,}"
        )

    return chunk_ids


def extract_chunk_to_file(src_layer, id_field, id_values, out_path):
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    delete_shapefile(out_path)

    def fmt(v):
        if isinstance(v, (int, float)):
            return str(v)
        return "'" + str(v).replace("'", "''") + "'"

    expr = f"\"{id_field}\" IN ({','.join(fmt(v) for v in id_values)})"

    mem = processing.run(
        "native:extractbyexpression",
        {"INPUT": src_layer, "EXPRESSION": expr, "OUTPUT": "memory:"},
    )["OUTPUT"]

    processing.run("native:savefeatures", {"INPUT": mem, "OUTPUT": out_path})

    return out_path


# ---------- merge + CLEAN + SPLIT helpers ----------


def split_layer_by_distance(layer, out_dir, prefix):
    """
    Given a cleaned layer that has field:
      distance
    write:
      <prefix>_<distance>m.shp  (e.g., N45_500m.shp)
    """
    os.makedirs(out_dir, exist_ok=True)

    if layer.fields().indexFromName("distance") == -1:
        raise RuntimeError(
            f"[SPLIT] Layer '{layer.name()}' has no 'distance' field to split on."
        )

    dists = unique_values(layer, "distance")
    print(
        f"[SPLIT] {prefix}: splitting into {len(dists)} distance layers using 'distance'"
    )

    for d in dists:
        try:
            d_int = int(round(float(d)))
        except Exception:
            d_int = str(d)

        mem = processing.run(
            "native:extractbyattribute",
            {
                "INPUT": layer,
                "FIELD": "distance",
                "OPERATOR": 0,
                "VALUE": d,
                "OUTPUT": "memory:",
            },
        )["OUTPUT"]

        out_path = os.path.join(out_dir, f"{prefix}_{d_int}m.shp")
        delete_shapefile(out_path)

        processing.run("native:savefeatures", {"INPUT": mem, "OUTPUT": out_path})

        add_output_to_project(out_path, f"{prefix}_{d_int}m")
        print(f"   [SPLIT] wrote {out_path}")


def clean_merged_schema_in_place(layer):
    """
    Keep only:
      Hylak_id, Lake_name, Country, Continent, Poly_src, distance_2
    then rename:
      distance_2 -> distance
    (ringId was removed from final outputs by request)
    """
    delete_columns_from_layer(layer, ["layer", "layer_2"], protected=[id_field])

    keep = ["Hylak_id", "Lake_name", "Country", "Continent", "Poly_src", "distance_2"]
    keep_only_columns(layer, keep)

    rename_field(layer, "distance_2", "distance")


def merge_buffers_across_chunks(root_dir, delete_chunk_buffers=True):
    directions = [name for (name, _, _) in WEDGE_SPECS]
    combined_dir = os.path.join(root_dir, "combined")
    os.makedirs(combined_dir, exist_ok=True)

    chunk_dirs = [
        os.path.join(root_dir, d)
        for d in sorted(os.listdir(root_dir))
        if d.startswith("chunk_") and os.path.isdir(os.path.join(root_dir, d))
    ]
    if not chunk_dirs:
        print("[MERGE] No chunk_* directories found; nothing to merge.")
        return

    print(
        "\n[MERGE] Combining per-chunk buffer files by direction, then cleaning + splitting by distance..."
    )

    proj = QgsProject.instance()

    for dir_code in directions:
        per_chunk_paths = []
        per_chunk_layer_names = set()

        for cdir in chunk_dirs:
            buffers_dir = os.path.join(cdir, "buffers")
            if not os.path.isdir(buffers_dir):
                continue

            for fname in os.listdir(buffers_dir):
                if not fname.lower().endswith(".shp"):
                    continue
                if not fname.startswith(f"buffer_{dir_code}_"):
                    continue
                if "_chunk_" not in fname:
                    continue

                full_path = os.path.join(buffers_dir, fname)
                per_chunk_paths.append(full_path)
                per_chunk_layer_names.add(os.path.splitext(fname)[0])

        if not per_chunk_paths:
            print(f"   [MERGE] {dir_code}: no chunk files found, skipping.")
            continue

        out_path = os.path.join(combined_dir, f"{dir_code}.shp")
        delete_shapefile(out_path)

        print(
            f"   [MERGE] {dir_code}: merging {len(per_chunk_paths)} chunk files -> {out_path}"
        )

        processing.run(
            "native:mergevectorlayers", {"LAYERS": per_chunk_paths, "OUTPUT": out_path}
        )

        merged_layer = add_output_to_project(out_path, dir_code)

        clean_merged_schema_in_place(merged_layer)
        split_layer_by_distance(merged_layer, combined_dir, dir_code)

        if not KEEP_UNSPLIT_COMBINED:
            remove_layer_from_project(merged_layer)
            delete_shapefile(out_path)

        if delete_chunk_buffers:
            for shp in per_chunk_paths:
                delete_shapefile(shp)
            for lname in per_chunk_layer_names:
                for lyr in proj.mapLayersByName(lname):
                    remove_layer_from_project(lyr)

    print(f"[MERGE] Done. Final outputs are in: {combined_dir}")


# ---------- core pipeline logic (reused for each chunk) ----------


def run_pipeline_for_input(input_path, chunk_dir=None, chunk_tag=None):
    ensure_processing_initialized()
    t0 = time.time()

    if chunk_dir is None:
        c_out_path = centroids_out_path
        c_name = centroids_name
        mrb_path_out = mrb_out_path
        diff_path_out = diff_out_path
        wedges_dir = wedges_out_dir or os.path.join(
            os.path.dirname(centroids_out_path), "out"
        )
        inter_dir = intersections_out_dir or os.path.join(
            os.path.dirname(diff_path_out), "buffers"
        )
    else:
        os.makedirs(chunk_dir, exist_ok=True)
        c_out_path = os.path.join(chunk_dir, "centroids.shp")
        c_name = f"centroids_{chunk_tag or 'chunk'}"
        mrb_path_out = os.path.join(chunk_dir, "multiring_buffer.shp")
        diff_path_out = os.path.join(chunk_dir, "buffer_difference.shp")
        wedges_dir = os.path.join(chunk_dir, "wedges")
        inter_dir = os.path.join(chunk_dir, "buffers")

    os.makedirs(inter_dir, exist_ok=True)

    lakes = get_or_load_layer(
        input_path, display_name=f"lakes_{chunk_tag}" if chunk_tag else None
    )
    t_load = time.time()
    print(f"[TIMING] Load lakes ({chunk_tag or 'full'}): {t_load - t0:.2f} s")

    delete_columns_from_layer(lakes, delete_columns, protected=[id_field])

    if use_smooth:
        print(
            f"   Smoothing lakes with iterations={smooth_iterations}, "
            f"offset={smooth_offset}, max_angle={smooth_max_angle}..."
        )
        lakes_smoothed = smooth_layer(
            lakes, smooth_iterations, smooth_offset, smooth_max_angle
        )
        lakes = fix_geoms(lakes_smoothed)
        t_smooth = time.time()
        print(f"[TIMING] Smooth + fix: {t_smooth - t_load:.2f} s")
    else:
        t_smooth = t_load

    if use_simplify:
        print(f"   Simplifying lakes with tolerance={simplify_tolerance}...")
        lakes_simplified = simplify_layer(lakes, simplify_tolerance, method=0)
        lakes = fix_geoms(lakes_simplified)
        t_simplify = time.time()
        print(f"[TIMING] Simplify + fix: {t_simplify - t_smooth:.2f} s")
    else:
        t_simplify = t_smooth

    mrb_layer, mrb_path = make_multiring_constant_buffer(
        lakes,
        mrb_rings,
        mrb_distance,
        mrb_path_out,
        layer_name=(
            f"buffers_{mrb_distance}x{mrb_rings}"
            if chunk_tag is None
            else f"buffers_{chunk_tag}"
        ),
    )
    t_mrb = time.time()
    print(f"[TIMING] Multi-ring buffer: {t_mrb - t_simplify:.2f} s")

    diff_layer, diff_path = difference_by_id(
        lakes, mrb_layer, id_field, diff_path_out, run_fix=run_fix_geometries
    )
    t_diff = time.time()
    print(f"[TIMING] Difference by ID: {t_diff - t_mrb:.2f} s")

    remove_layer_from_project(mrb_layer)

    outer_rings_layer = select_outer_rings(
        diff_layer, id_field, distance_field="distance"
    )
    t_outer = time.time()
    print(f"[TIMING] Select outer rings: {t_outer - t_diff:.2f} s")

    diff_diss_layer = dissolve_by_id_memory(outer_rings_layer, id_field)

    ensure_width_height_fields(diff_diss_layer, "width", "height")
    t_wh = time.time()
    print(f"[TIMING] Dissolve + width/height: {t_wh - t_outer:.2f} s")

    centroids_layer, centroids_path = make_centroids(
        diff_diss_layer, c_out_path, c_name, use_pos=use_point_on_surface
    )
    t_centroids = time.time()
    print(f"[TIMING] Centroids: {t_centroids - t_wh:.2f} s")

    wedges = make_wedges(centroids_layer, wedges_dir)
    t_wedges = time.time()
    print(f"[TIMING] Wedges: {t_wedges - t_centroids:.2f} s")

    for wedge_name, wedge_layer, wedge_path in wedges:
        if chunk_tag:
            base_name = f"buffer_{wedge_name}_{chunk_tag}"
        else:
            base_name = f"buffer_{wedge_name}"
        out_path = os.path.join(inter_dir, f"{base_name}.shp")

        intersection_by_id(
            wedge_path,
            diff_path,
            id_field,
            out_path,
            layer_name=base_name,
            run_fix=run_fix_geometries,
        )

    t_intersections = time.time()
    print(f"[TIMING] Intersections (all wedges): {t_intersections - t_wedges:.2f} s")

    remove_layer_from_project(centroids_layer)
    remove_layer_from_project(diff_layer)
    for wedge_name, wedge_layer, wedge_path in wedges:
        remove_layer_from_project(wedge_layer)
    remove_layer_from_project(lakes)

    print(f"✅ Done run [{chunk_tag or 'FULL'}].")
    print(f"[TIMING] Run runtime: {t_intersections - t0:.2f} s")


# ---------- drivers ----------


def run_single():
    run_pipeline_for_input(in_path, chunk_dir=None, chunk_tag=None)


def run_in_chunks():
    ensure_processing_initialized()
    os.makedirs(chunk_out_root_dir, exist_ok=True)

    lakes_full = get_or_load_layer(in_path, display_name="HUGE_LAKES")

    chunks = build_chunks_by_vertices(
        lakes_full,
        id_field=id_field,
        target_vertices_per_chunk=target_vertices_per_chunk,
        max_chunks=max_chunks,
        chunking_default=chunking_default,
        chunking_ratio=chunking_ratio,
    )

    n_chunks = len(chunks)
    total_ids = sum(len(c) for c in chunks)
    total_features = lakes_full.featureCount()

    print("\n===================================")
    print("[RUN] Starting chunked processing")
    print(f"   total chunks: {n_chunks}")
    print(f"   total {id_field} ids: {total_ids:,}")
    print(f"   total features: {total_features:,}")
    print("===================================\n")

    remaining_ids = total_ids
    remaining_chunks = n_chunks
    remaining_features = total_features

    global_start = time.time()

    for i, ids in enumerate(chunks, start=1):
        chunk_tag = f"chunk_{i:03d}"
        chunk_dir = os.path.join(chunk_out_root_dir, chunk_tag)
        os.makedirs(chunk_dir, exist_ok=True)

        print(
            "\n--------------------------------------------------------------------------------"
        )
        print(f"[RUN] {chunk_tag} ({i}/{n_chunks})")
        print(f"   ids in this chunk: {len(ids):,}")
        print(f"   chunks remaining (including this): {remaining_chunks}")
        print(f"   ids remaining (including this): {remaining_ids:,}")
        print(f"   features remaining (including this): {remaining_features:,}")
        print(
            "--------------------------------------------------------------------------------"
        )

        chunk_input_path = os.path.join(chunk_dir, "input.shp")
        t_extract0 = time.time()
        chunk_input = extract_chunk_to_file(
            lakes_full, id_field, ids, out_path=chunk_input_path
        )
        t_extract1 = time.time()
        print(f"   [TIMING] Extract chunk to SHP: {t_extract1 - t_extract0:.2f} s")
        print(f"   chunk input path: {chunk_input}")

        chunk_layer = get_or_load_layer(
            chunk_input, display_name=f"chunk_input_{chunk_tag}"
        )
        chunk_feat_count = chunk_layer.featureCount()
        print(f"   chunk features (actual): {chunk_feat_count:,}")

        try:
            run_pipeline_for_input(
                chunk_input, chunk_dir=chunk_dir, chunk_tag=chunk_tag
            )
            ok = True
        except Exception as e:
            print(f"❌ ERROR in {chunk_tag}: {e}")
            ok = False
        finally:
            remove_layer_from_project(chunk_layer)
            delete_shapefile(chunk_input_path)
            remove_layers_in_chunk_dir(chunk_dir)

        remaining_chunks -= 1
        remaining_ids -= len(ids)
        remaining_features -= chunk_feat_count

        print(f"[PROGRESS] Finished {chunk_tag} (success={ok}).")
        print(f"   chunks remaining:   {remaining_chunks}")
        print(f"   ids remaining:      {remaining_ids:,}")
        print(f"   features remaining: {max(0, remaining_features):,}")

    elapsed = time.time() - global_start
    print("\n===================================")
    print("✅ ALL CHUNKS COMPLETE")
    print(f"   output root: {chunk_out_root_dir}")
    print(f"   total runtime: {elapsed/60:.1f} minutes")
    print("===================================\n")

    remove_layer_from_project(lakes_full)
    for lyr in QgsProject.instance().mapLayersByName("HUGE_LAKES"):
        remove_layer_from_project(lyr)

    try:
        merge_buffers_across_chunks(chunk_out_root_dir, delete_chunk_buffers=True)
    except Exception as e:
        print(f"⚠️ [MERGE] Failed to merge buffer chunk files: {e}")


# ---------- entry point ----------

if use_chunking:
    run_in_chunks()
else:
    run_single()
