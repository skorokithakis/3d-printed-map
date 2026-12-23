#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = ["numpy", "scipy", "pillow", "shapely", "manifold3d", "trimesh", "requests"]
# ///
"""Make a printable relief map (terrain, sea and buildings) from OpenStreetMap and AWS terrain tiles."""

import argparse
import hashlib
import io
import itertools
import json
import math
import os
import re
import sys
import time
import zipfile
from dataclasses import dataclass
from pathlib import Path

import manifold3d
import numpy
import requests
import shapely
import trimesh
from PIL import Image
from scipy.ndimage import gaussian_filter, map_coordinates
from shapely.geometry import LineString, Point, Polygon, box
from shapely.ops import polygonize, unary_union

# The highest zoom that the elevation tiles have.
MAXIMUM_TILE_ZOOM = 15
# The source data is about 30 m wide per sample. Smoothing this far, in pixels at the highest zoom (about 20 m on the
# ground), removes its steps and noise. It is the same distance on the ground at every zoom.
SMOOTHING_PIXELS = 6
EQUATOR_METRES = 40_075_017
# Terrain detail follows what can be printed, not the ground, so that large areas do not grow the mesh.
GRID_SPACING_MILLIMETRES = 1.17
# Terrain detail grows with the print, so this also bounds memory and the number of elevation tiles.
MAXIMUM_SIZE_MILLIMETRES = 500
METRES_PER_FLOOR = 3.2
MAXIMUM_SIDE_METRES = 30_000
# The largest whole number that the page can hold exactly, so that it and the command line use the same seed.
MAXIMUM_SEED = 2**53 - 1
# Over this, buildings and piers are too small to print and too many to download.
MAXIMUM_BUILDING_SIDE_METRES = 5_000
METRES_PER_DEGREE = 111_195.0
# How far beyond the rectangle the coastline is requested, to tell which side of it the rectangle is on.
COAST_MARGIN_DEGREES = 0.01
# Used only when no coastline is near. The elevation tiles are exactly 0 m over open sea (offshore of Kalamaria and in
# the middle of the Aegean), while the hills behind Kalamaria are 36 m and higher. 1 m stays clear of the sea value
# and still accepts low plains such as the Axios delta, which is about 3 m.
MINIMUM_LAND_METRES = 1.0
# Thinner than this does not print: two 0.2 mm layers for the sea, one for the water and for the base below it.
MINIMUM_SEA_MILLIMETRES = 0.4
MINIMUM_WATER_MILLIMETRES = 0.2
MINIMUM_BASE_MILLIMETRES = 0.2
CACHE = Path(__file__).resolve().parent / "cache"
HEADERS = {"User-Agent": "kalamaria-relief-map/1.0"}
OVERPASS_RETRY_WAITS_SECONDS = (5, 15, 45)
# Every other error status means that the same request would fail again.
TRANSIENT_STATUS_CODES = {408, 429, 500, 502, 503, 504}


class InvalidInputError(ValueError):
    """The rectangle or a dimension cannot produce a print. The message is meant to be shown to the user."""


class MapServerBusyError(requests.RequestException):
    """The OpenStreetMap server gave no complete answer, even after retries."""


@dataclass(frozen=True)
class Statistics:
    size_millimetres: tuple[float, float, float]
    scale_denominator: float
    width_metres: float
    depth_metres: float
    buildings: int
    buildings_with_height: int
    sea_surface_millimetres: float
    has_sea: bool
    buildings_included: bool
    terrain_minimum_metres: float
    terrain_maximum_metres: float


@dataclass(frozen=True)
class ReliefMap:
    """A print in millimetres. The water part is None without coloured water or without sea."""

    land: manifold3d.Manifold
    water: manifold3d.Manifold | None
    statistics: Statistics


def overpass_failure(response: requests.Response) -> str | None:
    if not response.ok:
        return f"HTTP status {response.status_code}"
    try:
        remark = response.json().get("remark", "")
    except requests.JSONDecodeError:
        # Overpass reports overload as an HTML page with status 200.
        return "the reply was not JSON"
    # A query that dies on the server still returns status 200 and valid JSON, with incomplete elements.
    if any(sign in remark for sign in ("runtime error", "timeout", "timed out")):
        return remark
    return None


def request_overpass(url: str, data: dict[str, str]) -> bytes:
    for wait in (*OVERPASS_RETRY_WAITS_SECONDS, None):
        try:
            response = requests.post(url, data=data, headers=HEADERS, timeout=120)
        except (requests.ConnectionError, requests.Timeout, requests.exceptions.ChunkedEncodingError) as error:
            failure = str(error)
        else:
            if response.status_code not in TRANSIENT_STATUS_CODES:
                response.raise_for_status()
            failure = overpass_failure(response)
            if failure is None:
                return response.content
        if wait is not None:
            print(f"OpenStreetMap request failed ({failure}). Retrying in {wait} s.", file=sys.stderr, flush=True)
            time.sleep(wait)
    raise MapServerBusyError(f"OpenStreetMap request failed: {failure}")


def fetch(name: str, url: str, data: dict[str, str] | None = None) -> bytes:
    """Return the cached file, downloading it first if needed. A request with data goes to Overpass."""
    path = CACHE / name
    if not path.exists():
        if data:
            content = request_overpass(url, data)
        else:
            response = requests.get(url, headers=HEADERS, timeout=120)
            response.raise_for_status()
            content = response.content
        CACHE.mkdir(exist_ok=True)
        # An interrupted write must not leave a truncated file that later runs would trust.
        partial = path.with_name(f"{path.name}.{os.getpid()}.tmp")
        partial.write_bytes(content)
        partial.replace(path)
    return path.read_bytes()


def tile_position(longitude: numpy.ndarray, latitude: numpy.ndarray, zoom: int) -> tuple[numpy.ndarray, numpy.ndarray]:
    count = 2**zoom
    y = (1 - numpy.arcsinh(numpy.tan(numpy.radians(latitude))) / math.pi) / 2 * count
    return (longitude + 180) / 360 * count, y


def elevation_zoom(spacing_metres: float, latitude: float) -> int:
    """The lowest tile zoom that has at least two pixels for each grid spacing."""
    pixel_at_zoom_0 = EQUATOR_METRES * math.cos(math.radians(latitude)) / 256
    return min(MAXIMUM_TILE_ZOOM, max(0, math.ceil(math.log2(2 * pixel_at_zoom_0 / spacing_metres))))


def elevation(longitude: numpy.ndarray, latitude: numpy.ndarray, zoom: int) -> numpy.ndarray:
    x, y = tile_position(longitude, latitude, zoom)
    left, top = int(x.min()) - 1, int(y.min()) - 1
    right, bottom = int(x.max()) + 1, int(y.max()) + 1
    rows = []
    for tile_y in range(top, bottom + 1):
        row = []
        for tile_x in range(left, right + 1):
            # The margin around a rectangle at the date line continues on the other side of the world.
            name = f"{zoom}/{tile_x % 2**zoom}/{tile_y}.png"
            url = f"https://s3.amazonaws.com/elevation-tiles-prod/terrarium/{name}"
            pixels = numpy.asarray(Image.open(io.BytesIO(fetch(name.replace("/", "_"), url))).convert("RGB"), float)
            row.append(pixels[..., 0] * 256 + pixels[..., 1] + pixels[..., 2] / 256 - 32768)
        rows.append(numpy.hstack(row))
    metres = gaussian_filter(numpy.vstack(rows), SMOOTHING_PIXELS * 2 ** (zoom - MAXIMUM_TILE_ZOOM))
    return map_coordinates(metres, [(y - top) * 256 - 0.5, (x - left) * 256 - 0.5], order=1)


def extrude(shape: shapely.Geometry, bottom: float, top: float) -> manifold3d.Manifold:
    rings = []
    for part in shapely.get_parts(shape):
        if part.geom_type == "Polygon":
            # CrossSection fills by winding direction, so holes must run clockwise.
            part = shapely.geometry.polygon.orient(part)
            rings += [numpy.asarray(ring.coords)[:-1] for ring in (part.exterior, *part.interiors)]
    section = manifold3d.CrossSection(rings)
    return manifold3d.Manifold.extrude(section, top - bottom).translate((0, 0, bottom))


def terrain_solid(heights: numpy.ndarray, xs: numpy.ndarray, ys: numpy.ndarray) -> manifold3d.Manifold:
    rows, columns = heights.shape
    grid_x, grid_y = numpy.meshgrid(xs, ys)
    top = numpy.column_stack([grid_x.ravel(), grid_y.ravel(), heights.ravel()])
    bottom = top * [1, 1, 0]
    index = numpy.arange(rows * columns).reshape(rows, columns)
    a, b, c, d = (part.ravel() for part in (index[:-1, :-1], index[:-1, 1:], index[1:, 1:], index[1:, :-1]))
    upper = numpy.vstack([numpy.column_stack([a, b, c]), numpy.column_stack([a, c, d])])
    lower = upper[:, ::-1] + len(top)
    loop = numpy.concatenate([index[0, :-1], index[:-1, -1], index[-1, :0:-1], index[:0:-1, 0]])
    following = numpy.roll(loop, -1)
    walls = numpy.vstack(
        [
            numpy.column_stack([loop, loop + len(top), following + len(top)]),
            numpy.column_stack([loop, following + len(top), following]),
        ]
    )
    vertices = numpy.vstack([top, bottom]).astype(numpy.float32)
    mesh = manifold3d.Mesh(vertices, numpy.vstack([upper, lower, walls]).astype(numpy.uint32))
    return manifold3d.Manifold(mesh)


def polygons(shape: shapely.Geometry) -> shapely.Geometry:
    """Drop the lines and points that an intersection leaves where shapes only touch."""
    return shapely.union_all([part for part in shapely.get_parts(shape) if part.geom_type == "Polygon"])


def coastal_land(coast: list[list[tuple[float, float]]], domain: Polygon) -> shapely.Geometry | None:
    """The part of the domain on the land side of the coastline, or None if no coastline divides the domain."""
    segments = [segment for points in coast for segment in itertools.pairwise(points)]
    if not segments:
        return None
    lines = [LineString(segment) for segment in segments]
    tree = shapely.STRtree(lines)
    pieces = []
    divided = False
    for face in polygonize(unary_union([domain.boundary, *lines])):
        if not domain.contains(face.representative_point()):
            continue
        # Oriented this way, the face is on the left of every edge, including the edges around its holes.
        face = shapely.geometry.polygon.orient(face)
        votes = 0.0
        for ring in (face.exterior, *face.interiors):
            for a, b in itertools.pairwise(ring.coords):
                middle = Point((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)
                nearest = segments[tree.nearest(middle)]
                if LineString(nearest).distance(middle) > 1e-6:
                    continue
                # OpenStreetMap draws coastlines with land on the left.
                votes += (b[0] - a[0]) * (nearest[1][0] - nearest[0][0]) + (b[1] - a[1]) * (nearest[1][1] - nearest[0][1])
        divided = divided or votes != 0
        if votes > 0:
            pieces.append(face)
    return unary_union(pieces) if divided else None


def random_floor_count(seed: int, element: str, lowest: int, highest: int) -> int:
    """A number of floors that depends only on the seed and the OpenStreetMap element, such as "way/123"."""
    # Not hash(), which gives different values for the same string in every process.
    digest = hashlib.sha256(f"{seed}/{element}".encode()).digest()
    return lowest + int.from_bytes(digest[:8]) % (highest - lowest + 1)


def building_metres(tags: dict[str, str], area: float, default_floors: float) -> tuple[float, bool]:
    for key, factor in (("height", 1.0), ("building:levels", METRES_PER_FLOOR)):
        match = re.match(r"\d+(\.\d+)?", tags.get(key, ""))
        if match:
            return float(match[0]) * factor, True
    # Small footprints are mostly kiosks and sheds, not apartment blocks.
    return (default_floors if area >= 60 else 1) * METRES_PER_FLOOR, False


def validate(
    bbox: tuple[float, float, float, float], dimensions: dict[str, float], coloured_water: bool, random_floors: bool
) -> None:
    west, south, east, north = bbox
    for label, value in {"west": west, "south": south, "east": east, "north": north, **dimensions}.items():
        if not math.isfinite(value):
            raise InvalidInputError(f"{label} must be a finite number.")
    if not (-180 <= west <= 180 and -180 <= east <= 180 and -85 <= south <= 85 and -85 <= north <= 85):
        raise InvalidInputError("Longitude must be within -180 to 180 and latitude within -85 to 85.")
    if east <= west or north <= south:
        raise InvalidInputError("The rectangle is empty or inverted: east must exceed west and north must exceed south.")
    width, depth = rectangle_metres(bbox)
    if max(width, depth) > MAXIMUM_SIDE_METRES:
        raise InvalidInputError(f"The area is {width:.0f} x {depth:.0f} m. No side may exceed {MAXIMUM_SIDE_METRES} m.")
    if not 0 < dimensions["size"] <= MAXIMUM_SIZE_MILLIMETRES:
        raise InvalidInputError(f"The print size must be greater than zero and at most {MAXIMUM_SIZE_MILLIMETRES} mm.")
    if dimensions["sea_thickness"] < MINIMUM_SEA_MILLIMETRES:
        raise InvalidInputError(f"The sea thickness must be at least {MINIMUM_SEA_MILLIMETRES} mm.")
    for label in ("terrain_exaggeration", "building_exaggeration", "coast_step"):
        if dimensions[label] < 0:
            raise InvalidInputError(f"{label} must not be negative.")
    if random_floors:
        for label, description in (
            ("lowest_floors", "lowest number of floors"),
            ("highest_floors", "highest number of floors"),
            ("seed", "seed"),
        ):
            if dimensions[label] < 0 or dimensions[label] % 1:
                raise InvalidInputError(f"The {description} must be a whole number, zero or more.")
        if dimensions["lowest_floors"] > dimensions["highest_floors"]:
            raise InvalidInputError("The lowest number of floors must not be above the highest.")
        if dimensions["seed"] > MAXIMUM_SEED:
            raise InvalidInputError(f"The seed must be at most {MAXIMUM_SEED}.")
    elif dimensions["default_floors"] < 0:
        raise InvalidInputError("default_floors must not be negative.")
    if coloured_water:
        if dimensions["water_depth"] < MINIMUM_WATER_MILLIMETRES:
            raise InvalidInputError(f"The water layer depth must be at least {MINIMUM_WATER_MILLIMETRES} mm.")
        # Rounded because, for example, 1.0 - 0.8 is slightly less than 0.2 in floating point.
        if round(dimensions["sea_thickness"] - dimensions["water_depth"], 6) < MINIMUM_BASE_MILLIMETRES:
            raise InvalidInputError(
                f"The water layer depth must leave at least {MINIMUM_BASE_MILLIMETRES} mm of the sea thickness below it."
            )


def rectangle_metres(bbox: tuple[float, float, float, float]) -> tuple[float, float]:
    west, south, east, north = bbox
    metres_x = METRES_PER_DEGREE * math.cos(math.radians((south + north) / 2))
    return (east - west) * metres_x, (north - south) * METRES_PER_DEGREE


def generate(
    bbox: tuple[float, float, float, float],
    *,
    size: float = 160,
    terrain_exaggeration: float = 1.0,
    building_exaggeration: float = 1.0,
    default_floors: float = 4,
    random_floors: bool = False,
    lowest_floors: int = 3,
    highest_floors: int = 6,
    seed: int = 1,
    sea_thickness: float = 2.0,
    coast_step: float = 0.8,
    coloured_water: bool = False,
    water_depth: float = 0.8,
) -> ReliefMap:
    """Build the relief map of a (west, south, east, north) rectangle.

    size is the longest side of the print; it, sea_thickness, coast_step and water_depth are in millimetres.
    With random_floors, a building without height data gets from lowest_floors to highest_floors floors instead of
    default_floors. Its number depends only on the seed and the building.
    Raises InvalidInputError for unusable input and requests.RequestException when a download fails.
    """
    dimensions = {
        "size": size,
        "terrain_exaggeration": terrain_exaggeration,
        "building_exaggeration": building_exaggeration,
        "sea_thickness": sea_thickness,
        "coast_step": coast_step,
        "water_depth": water_depth,
    }
    # Only the settings in use are checked, so that a leftover value in the other ones does not matter.
    if random_floors:
        dimensions |= {"lowest_floors": lowest_floors, "highest_floors": highest_floors, "seed": seed}
    else:
        dimensions["default_floors"] = default_floors
    validate(bbox, dimensions, coloured_water, random_floors)

    west, south, east, north = bbox
    width, depth = rectangle_metres(bbox)
    metres_y = METRES_PER_DEGREE
    metres_x = width / (east - west)
    scale = size / max(width, depth)
    frame = box(0, 0, width * scale, depth * scale)

    def project(points: list[dict[str, float]]) -> list[tuple[float, float]]:
        return [((p["lon"] - west) * metres_x * scale, (p["lat"] - south) * metres_y * scale) for p in points]

    area = f"{south},{west},{north},{east}"
    buildings_included = max(width, depth) <= MAXIMUM_BUILDING_SIDE_METRES
    # The coastline needs a margin so that it crosses the frame edge completely.
    selectors = (
        # Overpass rejects longitudes outside -180 to 180.
        f'way["natural"="coastline"]({south - COAST_MARGIN_DEGREES},{max(-180, west - COAST_MARGIN_DEGREES)}'
        f',{north + COAST_MARGIN_DEGREES},{min(180, east + COAST_MARGIN_DEGREES)});'
    )
    if buildings_included:
        selectors += f'way["building"]({area});relation["building"]({area});way["man_made"~"^(pier|breakwater)$"]({area});'
    query = f"[out:json][timeout:90];({selectors});out geom;"
    name = "osm_" + "_".join(str(float(edge)) for edge in bbox) + ".json"
    elements = json.loads(fetch(name, "https://overpass-api.de/api/interpreter", {"data": query}))["elements"]

    coast, structures, relation_buildings = [], [], []
    way_buildings = {}
    assembled_outlines = set()
    for element in elements:
        tags = element["tags"]
        if element["type"] == "relation":
            rings = {"outer": [], "inner": []}
            for member in element["members"]:
                if member["role"] in rings and "geometry" in member:
                    rings[member["role"]].append(LineString(project(member["geometry"])))
            outer, inner = (unary_union(list(polygonize(unary_union(rings[role])))) if rings[role] else Polygon() for role in ("outer", "inner"))
            relation_buildings.append((outer.difference(inner), tags, f"relation/{element['id']}"))
            if not outer.is_empty:
                assembled_outlines.update(member["ref"] for member in element["members"] if member["role"] == "outer")
            continue
        points = project(element["geometry"])
        closed = len(points) > 3 and points[0] == points[-1]
        if tags.get("natural") == "coastline":
            coast.append(points)
        elif "building" in tags:
            if closed:
                way_buildings[element["id"]] = (Polygon(points).buffer(0), tags, f"way/{element['id']}")
        else:
            # 0.5 mm on each side is wide enough for two 0.4 mm extrusion lines.
            structures.append(Polygon(points).buffer(0) if closed else LineString(points).buffer(0.5))

    # An outline that is also tagged as a building would fill the courtyards of its relation.
    buildings = relation_buildings + [building for way, building in way_buildings.items() if way not in assembled_outlines]

    columns, rows = (max(2, round(side * scale / GRID_SPACING_MILLIMETRES)) for side in (width, depth))
    xs = numpy.linspace(0, width * scale, columns)
    ys = numpy.linspace(0, depth * scale, rows)
    grid_x, grid_y = numpy.meshgrid(xs, ys)
    zoom = elevation_zoom(max(width / columns, depth / rows), (south + north) / 2)
    metres = elevation(west + grid_x / scale / metres_x, south + grid_y / scale / metres_y, zoom)

    # A coastline outside the frame still says which side the frame is on, so classify a larger area and then cut.
    margin_x = COAST_MARGIN_DEGREES * metres_x * scale
    margin_y = COAST_MARGIN_DEGREES * metres_y * scale
    land = coastal_land(coast, box(-margin_x, -margin_y, width * scale + margin_x, depth * scale + margin_y))
    if land is None:
        if numpy.median(metres) <= MINIMUM_LAND_METRES:
            raise InvalidInputError(
                "Cannot tell land from sea here: there is no coastline nearby and the ground is at sea level. "
                "Move or enlarge the rectangle to include some coast."
            )
        land = frame
    land = unary_union([polygons(land.intersection(frame)), *structures]).buffer(0.03, join_style="mitre").intersection(frame)

    # Slivers narrower than a printer can draw do not count as sea.
    has_sea = frame.difference(land).area > 0.1
    if has_sea:
        # The elevation data has depths under the sea, and the model's sea is flat.
        metres = metres.clip(min=0)
    ground = sea_thickness + coast_step
    # Without sea there is nothing to tie the model to sea level, so its height starts at the lowest ground.
    lowest = 0 if has_sea else metres.min()
    heights = ground + (metres - lowest) * scale * terrain_exaggeration

    parts = [extrude(frame, 0, sea_thickness)]
    parts.append(terrain_solid(heights, xs, ys) ^ extrude(land, 0, heights.max() + 1))
    tagged = built = 0
    for shape, tags, identity in buildings if building_exaggeration else []:
        # Measured before the outline is adjusted for printing, so that neither the print size nor the edge of the
        # rectangle changes the height of a building.
        square_metres = shape.area / scale**2
        # Buildings that touch only at a corner make a non-manifold edge. Growing them slightly makes them overlap.
        shape = shape.simplify(0.02).buffer(0.03, join_style="mitre").intersection(frame)
        if shape.area < 0.3:
            continue
        floors = default_floors
        if random_floors:
            floors = random_floor_count(int(seed), identity, int(lowest_floors), int(highest_floors))
        tall, known = building_metres(tags, square_metres, floors)
        # On a slope, the flat roof of a building with no height would still rise above the ground.
        if tall == 0:
            continue
        tagged += known
        built += 1
        for footprint in shapely.get_parts(shape):
            if footprint.geom_type != "Polygon":
                continue
            x, y = footprint.representative_point().coords[0]
            base = map_coordinates(heights, [[y / ys[1]], [x / xs[1]]], order=1, mode="nearest")[0]
            parts.append(extrude(footprint, sea_thickness / 2, base + tall * scale * building_exaggeration))

    solid = manifold3d.Manifold.batch_boolean(parts, manifold3d.OpType.Add)
    water = None
    if coloured_water:
        water = extrude(frame.difference(land), sea_thickness - water_depth, sea_thickness)
        # Buildings reach down into the slab, and may stand where there is no land.
        for building in parts[2:]:
            water -= building
        if water.is_empty():
            water = None
    bounds = solid.bounding_box()
    statistics = Statistics(
        size_millimetres=(bounds[3] - bounds[0], bounds[4] - bounds[1], bounds[5] - bounds[2]),
        scale_denominator=1000 / scale,
        width_metres=width,
        depth_metres=depth,
        buildings=built,
        buildings_with_height=tagged,
        sea_surface_millimetres=sea_thickness,
        has_sea=has_sea,
        buildings_included=buildings_included,
        terrain_minimum_metres=float(metres.min()),
        terrain_maximum_metres=float(metres.max()),
    )
    return ReliefMap(solid if water is None else solid - water, water, statistics)


def to_trimesh(solid: manifold3d.Manifold) -> trimesh.Trimesh:
    mesh = solid.to_mesh()
    return trimesh.Trimesh(mesh.vert_properties[:, :3], mesh.tri_verts)


def write_3mf(relief: ReliefMap, path: Path) -> None:
    """Write one build item made of components, so that slicers keep the land and water parts together."""
    parts = [("Land", "#C8B89A", relief.land)]
    if relief.water is not None:
        parts.append(("Water", "#2F6FB0", relief.water))
    materials = "".join(f'<base name="{name}" displaycolor="{colour}"/>' for name, colour, _ in parts)
    objects, components = [], []
    for index, (name, _, solid) in enumerate(parts):
        # Object identifiers share one namespace with the material group, which is 1.
        identifier = index + 2
        mesh = to_trimesh(solid)
        vertices = "".join(f'<vertex x="{x:.9g}" y="{y:.9g}" z="{z:.9g}"/>' for x, y, z in mesh.vertices.tolist())
        triangles = "".join(f'<triangle v1="{a}" v2="{b}" v3="{c}"/>' for a, b, c in mesh.faces.tolist())
        objects.append(
            f'<object id="{identifier}" name="{name}" type="model" pid="1" pindex="{index}">'
            f"<mesh><vertices>{vertices}</vertices><triangles>{triangles}</triangles></mesh></object>"
        )
        components.append(f'<component objectid="{identifier}"/>')
    assembly = len(parts) + 2
    model = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<model unit="millimeter" xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02">'
        f'<resources><basematerials id="1">{materials}</basematerials>{"".join(objects)}'
        f'<object id="{assembly}" name="Relief map" type="model"><components>{"".join(components)}</components></object>'
        f'</resources><build><item objectid="{assembly}"/></build></model>'
    )
    content_types = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="model" ContentType="application/vnd.ms-package.3dmanufacturing-3dmodel+xml"/>'
        "</Types>"
    )
    relationships = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Target="/3D/3dmodel.model" Id="model" '
        'Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/>'
        "</Relationships>"
    )
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", content_types)
        archive.writestr("_rels/.rels", relationships)
        archive.writestr("3D/3dmodel.model", model)


def save(relief: ReliefMap, path: Path) -> None:
    """Write a 3MF or STL file, chosen by the suffix. STL cannot hold a separate water part."""
    suffix = path.suffix.lower()
    if suffix == ".3mf":
        write_3mf(relief, path)
    elif suffix == ".stl" and relief.water is None:
        to_trimesh(relief.land).export(path)
    else:
        raise InvalidInputError(f"Cannot write {path.name}: use .3mf, or .stl without coloured water.")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bbox", type=float, nargs=4, default=[22.9415, 40.5711, 22.9545, 40.5809], metavar=("WEST", "SOUTH", "EAST", "NORTH"))
    parser.add_argument("--size", type=float, default=160, help="longest side in mm")
    parser.add_argument("--terrain-exaggeration", type=float, default=1.0)
    parser.add_argument("--building-exaggeration", type=float, default=1.0)
    parser.add_argument("--default-floors", type=float, default=4)
    parser.add_argument("--random-floors", action="store_true", help="random floors where the height is unknown")
    parser.add_argument("--lowest-floors", type=int, default=3, help="with --random-floors")
    parser.add_argument("--highest-floors", type=int, default=6, help="with --random-floors")
    parser.add_argument("--seed", type=int, default=1, help="with --random-floors; another seed gives other floors")
    parser.add_argument("--sea-thickness", type=float, default=2.0, help="mm")
    parser.add_argument("--coast-step", type=float, default=0.8, help="mm between sea and lowest land")
    parser.add_argument("--coloured-water", action="store_true", help="write the water as a separate part of a 3MF")
    parser.add_argument("--water-depth", type=float, default=0.8, help="mm, thickness of the water part")
    parser.add_argument("--output", type=Path, help="default: relief.stl, or relief.3mf with coloured water")
    options = vars(parser.parse_args())
    output = options.pop("output") or Path("relief.3mf" if options["coloured_water"] else "relief.stl")
    if options["coloured_water"] and output.suffix.lower() != ".3mf":
        parser.error("--coloured-water needs a .3mf output")

    relief = generate(tuple(options.pop("bbox")), **options)
    save(relief, output)

    statistics = relief.statistics
    size = ", ".join(f"{side:.1f}" for side in statistics.size_millimetres)
    print(f"{output}: [{size}] mm, scale 1:{statistics.scale_denominator:.0f}, {statistics.width_metres:.0f} x {statistics.depth_metres:.0f} m")
    buildings = (
        f"buildings {statistics.buildings}, with height data {statistics.buildings_with_height}"
        if statistics.buildings_included
        else f"no buildings or piers (a side is over {MAXIMUM_BUILDING_SIDE_METRES} m)"
    )
    print(
        f"{buildings}; "
        f"terrain {statistics.terrain_minimum_metres:.1f} to {statistics.terrain_maximum_metres:.1f} m"
    )
    for name, solid in (("land", relief.land), ("water", relief.water)):
        if solid is not None:
            mesh = to_trimesh(solid)
            print(f"{name}: triangles {len(mesh.faces)}, watertight {mesh.is_watertight}, bodies {len(solid.decompose())}, volume {solid.volume() / 1000:.1f} cm3")


if __name__ == "__main__":
    main()
