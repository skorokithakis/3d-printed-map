# Relief map

Makes a 3D printable relief map of a rectangle on a map: terrain, sea and buildings. You get an STL file, or a 3MF file with the water as a separate part so that it can be printed in another colour.

## Running it

You need [uv](https://docs.astral.sh/uv/) and an internet connection. uv installs the Python dependencies.

```sh
./server.py
```

Then open http://127.0.0.1:8655/. `--port` changes the port. `--host 0.0.0.0` lets other devices on the network open the page; there is no password.

## Command line

```sh
./relief_map.py --bbox 22.9415 40.5711 22.9545 40.5809 --size 160 --coloured-water --output kalamaria.3mf
```

`--bbox` is west, south, east and north in degrees. `--size` is the longest side of the print in millimetres. `./relief_map.py --help` lists the other options.

Downloads are kept in `cache/` next to the script. Delete it to fetch fresh data.

## Data sources

### OpenStreetMap

Buildings, coastline and piers come from the [Overpass API](https://overpass-api.de/), and the map on the page from the OpenStreetMap tile servers. Map data © [OpenStreetMap contributors](https://www.openstreetmap.org/copyright), available under the Open Database License (ODbL).

### Elevation

[Terrain tiles on AWS](https://registry.opendata.aws/terrain-tiles/), originally from Mapzen. Their [attribution](https://github.com/tilezen/joerd/blob/master/docs/attribution.md) is:

- Mapzen
- ArcticDEM terrain data: DEM(s) were created from DigitalGlobe, Inc., imagery and funded under National Science Foundation awards 1043681, 1559691, and 1542736
- Australia terrain data © Commonwealth of Australia (Geoscience Australia) 2017
- Austria terrain data © offene Daten Österreichs – Digitales Geländemodell (DGM) Österreich
- Canada terrain data contains information licensed under the Open Government Licence – Canada
- Europe terrain data produced using Copernicus data and information funded by the European Union - EU-DEM layers
- Global ETOPO1 terrain data: U.S. National Oceanic and Atmospheric Administration
- Mexico terrain data source: INEGI, Continental relief, 2016
- New Zealand terrain data © 2011 Crown copyright (c) Land Information New Zealand and the New Zealand Government (all rights reserved)
- Norway terrain data © Kartverket
- United Kingdom terrain data © Environment Agency copyright and/or database right 2015. All rights reserved
- United States 3DEP (formerly NED) and global GMTED2010 and SRTM terrain data courtesy of the U.S. Geological Survey

### Place search

[Nominatim](https://nominatim.org/), with OpenStreetMap data (ODbL). The page uses the public server, whose [usage policy](https://operations.osmfoundation.org/policies/nominatim/) allows at most one request a second for the whole application, forbids search as you type and bulk searches, and requires attribution. The page waits between its own searches, but separate tabs and devices do not coordinate.

## Limits

- Most building heights are guesses. Few buildings in OpenStreetMap record a height or a number of floors, and the rest get the default you choose.
- Each side of the rectangle can be at most 30 km. Over 5 km, buildings and piers are left out.
- The longest side of the print can be at most 500 mm.
- A rectangle cannot cross the 180° meridian.
- Ground below sea level, such as Death Valley, is refused when there is no coastline nearby, because it looks the same as sea in the data.
- Very small buildings are left out, more of them as the area grows.
- Sea comes from the OpenStreetMap coastline. Lakes and rivers are printed as land.
- The page has been tested in Chromium only.
- The output has not been tested in a slicer.
