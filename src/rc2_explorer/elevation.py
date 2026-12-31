"""Bilinear sampling of local GeoTIFFs or cached Copernicus GLO-30 tiles."""

import math
import shutil
from contextlib import ExitStack
from functools import lru_cache
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.request import urlopen

import rasterio
from affine import TransformNotInvertibleError
from pyproj import Geod, Transformer
from rasterio.windows import Window

GEOD = Geod(ellps="WGS84")
CACHE = Path(".terrain-cache")


def tile_name(lon, lat):
    x, y = math.floor(lon), math.floor(lat)
    return (f"Copernicus_DSM_COG_10_{'S' if y < 0 else 'N'}{abs(y):02}_00_"
            f"{'W' if x < 0 else 'E'}{abs(x):03}_00_DEM")


def download(name):
    path = CACHE / f"{name}.tif"
    if not path.exists():
        CACHE.mkdir(exist_ok=True)
        url = f"https://copernicus-dem-30m.s3.amazonaws.com/{name}/{path.name}"
        print(f"Downloading {path.name} …", flush=True)
        with NamedTemporaryFile(dir=CACHE, delete_on_close=False) as tmp:
            with urlopen(url, timeout=90) as response:
                shutil.copyfileobj(response, tmp)
            tmp.flush()
            with rasterio.open(tmp.name) as src:
                if src.driver != "GTiff" or src.crs != "EPSG:4326":
                    raise ValueError(f"Invalid tile {name}")
                src.read(1, window=Window(0, 0, 1, 1))
            # Copy via a hard link so cleanup removes only the temporary name.
            path.hardlink_to(tmp.name)
    return path


class Elevation(ExitStack):
    """One consistent source for the launch, approach and survey."""

    def __init__(self, local=None):
        super().__init__()
        self.local = local
        self.source = str(local) if local else "Copernicus GLO-30 DSM (AWS 2021 release)"
        self.dates = set()
        self.rasters = {}
        self.block = lru_cache(maxsize=64)(self._read_block)

    def raster(self, lon, lat):
        key = self.local or tile_name(lon, lat)
        if key not in self.rasters:
            src = self.enter_context(rasterio.open(self.local or download(key)))
            if src.driver != "GTiff" or src.count != 1 or not src.crs:
                raise ValueError("Expected a single-band GeoTIFF with a CRS")
            if (src.units[0] or "m").lower() not in ("m", "metre", "meter", "metres", "meters"):
                raise ValueError("Elevation values must be in metres")
            for tags in (src.tags(), src.tags(1)):
                for name in ("ACQUISITION_DATE", "DATE_ACQUIRED", "ACQUISITION_DATETIME"):
                    if tags.get(name):
                        self.dates.add(tags[name])
            transform = Transformer.from_crs(4326, src.crs, always_xy=True)
            self.rasters[key] = src, transform
        return self.rasters[key]

    def resolution(self, lon, lat):
        src, transform = self.raster(lon, lat)
        xy = transform.transform(lon, lat, errcheck=True)
        try:
            col, row = ~src.transform @ xy
        except TransformNotInvertibleError as e:
            raise ValueError("Invalid raster transform") from e
        sizes = []
        for pixel in ((col + 1, row), (col, row + 1)):
            other = transform.transform(
                *(src.transform @ pixel), direction="INVERSE", errcheck=True
            )
            sizes.append(GEOD.inv(lon, lat, *other)[2])
        if not all(math.isfinite(size) and size > 0 for size in sizes):
            raise ValueError("Cannot determine raster resolution")
        return tuple(sizes)

    @staticmethod
    def _read_block(src, x, y):
        return src.read(1, window=Window(x * 256, y * 256, 256, 256), masked=True)

    def _value(self, src, col, row):
        if not self.local and not (0 <= col < src.width and 0 <= row < src.height):
            # A bilinear footprint can straddle a one-degree tile edge.
            lon, lat = src.xy(row, col)
            src, _ = self.raster(lon, lat)
            row, col = src.index(lon, lat)
        if not (0 <= col < src.width and 0 <= row < src.height):
            raise ValueError("Incomplete raster coverage")
        block = self.block(src, col // 256, row // 256)
        if block.mask.ndim and block.mask[row % 256, col % 256]:
            raise ValueError("Missing elevation (NoData)")
        value = float(block.data[row % 256, col % 256]) * src.scales[0] + src.offsets[0]
        if not math.isfinite(value):
            raise ValueError("Non-finite elevation")
        return value

    def height(self, lon, lat):
        src, transform = self.raster(lon, lat)
        x, y = ~src.transform @ transform.transform(lon, lat, errcheck=True)
        # Rasterio indexes from pixel corners. Interpolate between centres.
        x, y = round(x - 0.5, 9), round(y - 0.5, 9)
        i, j = math.floor(x), math.floor(y)
        try:
            return sum(weight * self._value(src, c, r)
                       for c in (i, i + 1) for r in (j, j + 1)
                       if (weight := (1 - abs(x - c)) * (1 - abs(y - r))) > 0)
        except ValueError as e:
            raise ValueError(f"{e} at {lat:.7f}, {lon:.7f}") from e
