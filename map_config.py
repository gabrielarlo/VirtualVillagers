"""Shared world-map configuration: seed bounds, place cells, terrain and zones.

One cell is 1x1 m. The seed is a 100x100 square centred on the origin:
x -50..49, y -50..49. Pure helpers only (no IO), so the engine, the UI and
the tests all share these tables.
"""

import hashlib
import math

SEED_MIN = -50
SEED_MAX = 49
SEED_DIAGONAL_RADIUS = math.ceil(math.sqrt(100 ** 2 + 100 ** 2))  # 142
DISPLAY_RADIUS = 100

TOTEM_CELL = (0, 0)

# Engine zone -> drawn zone template a villager roams in. Unknown zones fall
# back to "village" in the UI.
ZONE_TEMPLATE_FOR_ENGINE_ZONE = {
    "village": "village",
    "forest": "forest",
    "beach": "beach",
    "coast": "water",
}

# Place -> drawn zone template a villager is shown in, preferred over the engine
# zone's template when that drawn pool has cells (so a villager on the trail is
# drawn on the trail, not anywhere in the forest). shore and land have no
# unambiguous drawn counterpart and keep the engine zone template.
PLACE_TEMPLATE = {
    "square": "village", "shelter": "village",
    "clearing": "clearing", "trail": "trail", "cave": "mining",
    "sand": "beach", "waterline": "water", "sea": "water",
}

# Place -> integer cell inside the seed. The square is the totem cell.
PLACE_CELLS = {
    "square": (0, 0),
    "shelter": (3, 3),
    "clearing": (-30, 25),
    "trail": (-38, 33),
    "cave": (-45, 40),
    "sand": (30, 12),
    "waterline": (40, 6),
    "shore": (12, -30),
    "sea": (6, -42),
    # Generic open ground: the "open" engine zone's land place.
    "land": (10, 10),
}

TERRAIN = {
    "land": {"speed": 1.0, "walkable": True, "habitable": True, "color": "#7fb069"},
    "sand": {"speed": 0.8, "walkable": True, "habitable": True, "color": "#e8d8a8"},
    "beach": {"speed": 0.8, "walkable": True, "habitable": True, "color": "#f0e2b6"},
    "dirt": {"speed": 0.9, "walkable": True, "habitable": True, "color": "#b08968"},
    "fresh_water": {"speed": 0.6, "walkable": True, "habitable": True, "color": "#6fb7d6"},
    "river": {"speed": 0, "walkable": False, "needs_boat": True, "color": "#3d8bc2"},
    "sea": {"speed": 0, "walkable": False, "needs_boat": True, "color": "#1f6f9f"},
    "tree": {"speed": 0, "walkable": False, "harvestable": True, "color": "#2f5d33"},
}

# Fish per cast by water depth: shallow water holds less than deep water.
# Only stored water terrain counts: a missing row or unknown terrain yields 0.
WATER_FISH = {"fresh_water": 1, "river": 2, "sea": 3}


def fish_yield(terrain) -> int:
    """Fish per cast at a terrain, 0 for dry land or unknown terrain."""
    return WATER_FISH.get(terrain or "", 0)


# Zone seeding is generation, not full conversion: saving a drawn zone only
# seeds a deterministic random subset of its eligible cells. "density" is the
# probability a cell is generated (template terrain applied if set, plus its
# resources subject to "resource_density"); "resource_density" defaults to
# 1.0 (every generated cell gets the resource). Farm is a permission zone: it
# generates nothing, but villagers may claim farm cells inside it.
ZONE_TEMPLATES = {
    "village": {"label": "Village", "color": "#a4643a", "terrain": None, "resources": [],
                "density": 0, "resource_density": 0},
    "farm": {"label": "Farm", "color": "#8a6d3b", "terrain": None, "resources": [],
             "density": 0, "resource_density": 0},
    "no_build": {"label": "No build", "color": "#a6473a", "terrain": None, "resources": [],
                 "density": 0, "resource_density": 0},
    "trail": {"label": "Trail", "color": "#c9a46a", "terrain": "dirt", "resources": ["wild_food"],
              "density": 0.30, "resource_density": 1.0},
    "clearing": {"label": "Clearing", "color": "#7a9a55", "terrain": None, "resources": ["wild_food"],
                 "density": 0.50, "resource_density": 1.0},
    "forest": {"label": "Forest", "color": "#2f5d33", "terrain": "tree", "resources": ["wild_food"],
               "density": 0.35, "resource_density": 0.6},
    "mining": {"label": "Mining", "color": "#8a8d93", "terrain": None, "resources": ["mineral"], "hidden": True,
               "density": 0.20},
    "beach": {"label": "Beach", "color": "#d9b96a", "terrain": "beach", "resources": ["shellfish"],
              "density": 0.70},
    "water": {"label": "Water", "color": "#3d8bc2", "terrain": "fresh_water", "resources": ["fresh_water"],
              "density": 0.60},
}

# Water zone variants: the chosen water type decides the generated terrain and
# resources. "fresh" is the default and matches the water template above and
# keeps its density; river and sea fill every drawn cell (density 1.0) so the
# zone is water with no land gaps.
WATER_TYPES = {
    "fresh": {"label": "Fresh", "terrain": "fresh_water", "resources": ["fresh_water"], "density": 0.60},
    "river": {"label": "River", "terrain": "river", "resources": ["fresh_water", "wild_food"], "density": 1.0},
    "sea": {"label": "Sea", "terrain": "sea", "resources": ["shellfish"], "density": 1.0},
}


def _zone_roll(template, x, y, salt="") -> float:
    """Deterministic per-cell roll in [0, 1) for zone generation."""
    digest = hashlib.sha256(f"{template}:{x},{y}:{salt}".encode()).digest()
    return int.from_bytes(digest[:8], "big") / 2 ** 64

ASSETS = {
    "well": {"w": 2, "h": 2, "label": "Well", "color": "#6fb7d6"},
    # A bonfire is a gathering spot: villagers near it can light it and gather.
    "bonfire": {"w": 2, "h": 2, "label": "Bonfire", "color": "#d9742b"},
    "boat": {"w": 1, "h": 2, "label": "Boat", "color": "#8a5a2b", "rotatable": True},
    # A cottage is a shelter: plotted on the map it shows up as an ownerless
    # shelter object (variant cottage), not as a plain asset marker.
    "cottage": {"w": 2, "h": 2, "label": "Cottage", "color": "#b06a3b", "shelter": True},
    # A camping tent is a plain 1x2 marker. Both shelter kinds only stand on
    # walkable cells (see the UI save validation).
    "camping_tent": {"w": 1, "h": 2, "label": "Camping tent", "color": "#c98d5a"},
}

# Villager-built shelters: map footprint in cells (default orientation).
# Every shelter is at least 1x2; rot "h" swaps the axes.
SHELTER_FOOTPRINTS = {
    "bush_tent": (1, 2),
    "tent": (1, 2),
    "driftwood_hut": (2, 2),
    "cabin": (3, 2),
    "cottage": (3, 3),
    "stone_house": (3, 3),
    "clay_house": (3, 3),
}
SHELTER_DEFAULT_FOOTPRINT = (1, 2)


def shelter_footprint(variant, rot="") -> tuple:
    """(w, h) of a shelter variant; rot 'h'/'horizontal' swaps the axes."""
    w, h = SHELTER_FOOTPRINTS.get(variant, SHELTER_DEFAULT_FOOTPRINT)
    if rot in ("h", "horizontal"):
        return h, w
    return w, h


def shelter_capacity(variant, rot="") -> int:
    """How many villagers a shelter can house: half its footprint cells, at least 1."""
    w, h = shelter_footprint(variant, rot)
    return max(1, (w * h) // 2)


STORAGE_KG_PER_CELL = 20


def shelter_storage(variant, rot="") -> float:
    """Kilograms a shelter can store: 20 kg per footprint cell, 0 with no shelter."""
    if not variant:
        return 0
    w, h = shelter_footprint(variant, rot)
    return w * h * STORAGE_KG_PER_CELL


def footprint(kind, rot="") -> tuple:
    """(w, h) of an asset kind; rotatable kinds swap axes for rot 'h'/'horizontal'."""
    info = ASSETS.get(kind) or {}
    w, h = info.get("w", 1), info.get("h", 1)
    if info.get("rotatable") and rot in ("h", "horizontal"):
        return h, w
    return w, h

# 1 cell = 1 m, and the engine walks at 20 m/min (villager.WALK_SPEED), so the
# map rule must use the same 20 cells/min or logged times and map times diverge.
WALK_SPEED_CELLS_PER_MIN = 20.0


def walk_minutes(cell_a, cell_b, speed=WALK_SPEED_CELLS_PER_MIN, factor=1.0) -> int:
    """Minutes to walk between two cells: ceil(euclidean distance / (speed * factor)), min 1."""
    if not (0 < factor <= 1.0):
        factor = 1.0
    dist = math.hypot(cell_b[0] - cell_a[0], cell_b[1] - cell_a[1])
    return max(1, math.ceil(dist / (speed * factor)))


DEFAULT_TERRAIN = "sea"

# Terrain a plotted boat may occupy: it floats on water or docks on beach.
# A cell inside a drawn Beach zone also counts, whatever its terrain.
BOAT_TERRAINS = {"beach", "fresh_water", "river", "sea"}


def effective_terrain(terrain):
    """Unplotted cells (no stored row) default to sea."""
    return DEFAULT_TERRAIN if terrain is None else terrain


def can_enter(terrain, has_boat=False) -> bool:
    """Pure walkability check. Unplotted cells are sea: boat-gated."""
    info = TERRAIN.get(effective_terrain(terrain))
    if info is None:
        return False
    if info.get("walkable"):
        return True
    if info.get("needs_boat"):
        return bool(has_boat)
    return False


def is_habitable(terrain) -> bool:
    """Pure habitability check. Unplotted cells are sea: not habitable."""
    info = TERRAIN.get(effective_terrain(terrain))
    if info is None:
        return False
    return bool(info.get("habitable"))


def speed_factor(terrain) -> float:
    info = TERRAIN.get(effective_terrain(terrain))
    if info is None:
        return 0.0
    return float(info.get("speed", 0))


def spiral_cells(cx, cy, max_radius):
    """Yield cells in deterministic spiral (ring) order around (cx, cy).

    Ring 0 is the centre, ring r is the square border at Chebyshev distance r,
    walked clockwise starting at the top-left corner of the ring.
    """
    yield (cx, cy)
    for r in range(1, max_radius + 1):
        for x in range(cx - r, cx + r + 1):
            yield (x, cy + r)
        for y in range(cy + r - 1, cy - r - 1, -1):
            yield (cx + r, y)
        for x in range(cx + r - 1, cx - r - 1, -1):
            yield (x, cy - r)
        for y in range(cy - r + 1, cy + r):
            yield (cx - r, y)


def find_display_cell(cx, cy, occupied, walkable_at, land_at=None):
    """Total function: always returns a cell for a villager at (cx, cy).

    Pass 1: nearest walkable cell (spiral order, radius DISPLAY_RADIUS),
    skipping occupied cells and the totem cell. Pass 2 (when land_at is
    given): nearest non-totem, non-occupied cell that is dry land. Pass 3:
    nearest non-totem, non-occupied cell regardless of terrain. Last resort:
    first free non-totem cell scanning the seed row by row; if the whole seed
    is occupied, (1, 0) when free-ish else (cx, cy) (unless that is the totem,
    then (1, 0)). Never returns the totem cell unless every cell is taken.
    """
    occupied = set(occupied or ())
    # Pass 1: walkable.
    for cell in spiral_cells(cx, cy, DISPLAY_RADIUS):
        if cell == TOTEM_CELL or cell in occupied:
            continue
        if walkable_at(cell):
            return cell
    # Pass 2: dry land, so a villager without a boat is not drawn on open sea.
    if land_at is not None:
        for cell in spiral_cells(cx, cy, DISPLAY_RADIUS):
            if cell == TOTEM_CELL or cell in occupied:
                continue
            if land_at(cell):
                return cell
    # Pass 3: any non-totem, non-occupied cell.
    for cell in spiral_cells(cx, cy, DISPLAY_RADIUS):
        if cell == TOTEM_CELL or cell in occupied:
            continue
        return cell
    # Last resort: scan the seed for the first free non-totem cell.
    for y in range(SEED_MIN, SEED_MAX + 1):
        for x in range(SEED_MIN, SEED_MAX + 1):
            if (x, y) == TOTEM_CELL or (x, y) in occupied:
                continue
            return (x, y)
    # Everything occupied: keep the requested cell unless it is the totem.
    if (cx, cy) != TOTEM_CELL:
        return (cx, cy)
    return (1, 0)
