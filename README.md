# 3D-printed map

[![Model of the Aretsou marina in Kalamaria, with the sea in blue](images/kalamaria.jpg)](images/kalamaria.jpg)

Pick a rectangle on a map and get a 3D-printable model of it, with the terrain, the sea and the buildings. I wanted a relief map of a small part of Kalamaria to print, and this makes one of pretty much anywhere else too.

[![The page, with a rectangle selected on the map and a preview of the model](images/page.png)](images/page.png)

## What it does

- You can search for a place, then draw, move or resize the rectangle, up to 30 km on each side.
- You set the print size in millimetres, and the page keeps the proportions of the area, also when you drag a corner. Untick "Keep proportions" to change the shape by dragging, or to set the width and depth separately, which resizes the area instead.
- The terrain and the buildings each have their own exaggeration setting, because real terrain is surprisingly flat at this scale.
- Buildings with no height data can all get the same number of floors, or a random number in a range you set, which makes for a less flat-looking city. The same seed and range give each building the same number of floors every time.
- The sea can be a separate part in a 3MF file, for printers that can do more than one filament.
- If your printer only does one filament, you get an STL, and the page tells you at which height to swap to another colour.

Inland areas work as well. This is Lycabettus, in Athens:

[![Model of Lycabettus hill and the streets around it](images/lycabettus.jpg)](images/lycabettus.jpg)

Both pictures are renders of the generated files. I haven't printed one yet.

## Running it

You need [uv](https://docs.astral.sh/uv/) and an internet connection. uv installs everything else the first time you run it.

```sh
git clone https://github.com/skorokithakis/3d-printed-map.git
cd 3d-printed-map
./server.py
```

Then open http://127.0.0.1:8655/, select an area and press "Generate". It usually takes a few seconds, but the public OpenStreetMap server is often busy, and then it can take a minute or more.

Use `--port` to change the port, and `--host 0.0.0.0` to open the page from other devices on your network. There's no password, so don't put it on the internet like that.

## Command line

You can skip the page and run the generator directly:

```sh
./relief_map.py --bbox 22.9415 40.5711 22.9545 40.5809 --size 160 --coloured-water --output kalamaria.3mf
```

`--bbox` is west, south, east and north in degrees, and `--size` is the longest side of the print in millimetres. `./relief_map.py --help` lists the rest.

For random building heights, add `--random-floors --lowest-floors 3 --highest-floors 6 --seed 1`.

Downloads are kept in `cache/`, next to the script. Delete it if you want fresh data.

## Tips

- About 1 km on each side works well for a 160 mm print. The buildings get very small above that, and they're left out completely over 5 km.
- For large areas, set the terrain exaggeration to 3 or more. A 29 km area around Thessaloniki is only 5.8 mm tall without it.

## Limitations

- Most building heights are guesses. OpenStreetMap rarely has them (12 out of 1173 buildings in the picture at the top), so the rest get the number of floors you choose.
- The elevation data has about one sample every 30 m, so small or steep features get smoothed away. The rock pillars at Meteora don't show up at all.
- Only the sea counts as water. Lakes and rivers are printed as land.
- Ground below sea level, such as Death Valley, is refused when there's no coastline nearby, because it looks the same as sea in the data.
- The longest side of the print can be at most 500 mm, and the area can't cross the 180° meridian.
- I've only tested the page in Chromium, and I haven't tried the files in a slicer yet.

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

## Licence

The code is under the [GNU AGPL, version 3](LICENSE). The map and elevation data have their own licences, listed above.
