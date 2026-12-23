#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = ["numpy", "scipy", "pillow", "shapely", "manifold3d", "trimesh", "requests"]
# ///
"""Serve a local page for selecting a rectangle and downloading its printable relief map."""

import argparse
import base64
import json
import tempfile
import threading
import traceback
from dataclasses import asdict
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import manifold3d

from relief_map import (
    MAXIMUM_BUILDING_SIDE_METRES,
    MAXIMUM_SEED,
    MAXIMUM_SIDE_METRES,
    MAXIMUM_SIZE_MILLIMETRES,
    METRES_PER_DEGREE,
    MINIMUM_BASE_MILLIMETRES,
    MINIMUM_SEA_MILLIMETRES,
    MINIMUM_WATER_MILLIMETRES,
    InvalidInputError,
    MapServerBusyError,
    generate,
    save,
    to_trimesh,
)

PAGE = Path(__file__).resolve().parent / "page.html"
# The page takes its limits from the generator, so that the two cannot disagree.
LIMITS = {
    "maximumSideMetres": MAXIMUM_SIDE_METRES,
    "maximumSeed": MAXIMUM_SEED,
    "maximumSizeMillimetres": MAXIMUM_SIZE_MILLIMETRES,
    "maximumBuildingSideMetres": MAXIMUM_BUILDING_SIDE_METRES,
    "metresPerDegree": METRES_PER_DEGREE,
    "minimumSeaMillimetres": MINIMUM_SEA_MILLIMETRES,
    "minimumWaterMillimetres": MINIMUM_WATER_MILLIMETRES,
    "minimumBaseMillimetres": MINIMUM_BASE_MILLIMETRES,
}
DIMENSIONS = (
    "size",
    "terrain_exaggeration",
    "building_exaggeration",
    "default_floors",
    "lowest_floors",
    "highest_floors",
    "seed",
    "sea_thickness",
    "coast_step",
    "water_depth",
)
# Generation is memory hungry, and two runs could download the same cache file.
GENERATION = threading.Lock()


def preview_mesh(solid: manifold3d.Manifold) -> dict[str, list[float] | list[int]]:
    mesh = to_trimesh(solid)
    return {"vertices": mesh.vertices.round(3).ravel().tolist(), "faces": mesh.faces.ravel().tolist()}


def build(parameters: dict) -> dict:
    coloured_water = bool(parameters["coloured_water"])
    random_floors = bool(parameters["random_floors"])
    bbox = tuple(float(parameters[edge]) for edge in ("west", "south", "east", "north"))
    dimensions = {name: float(parameters[name]) for name in DIMENSIONS}
    with GENERATION:
        relief = generate(bbox, coloured_water=coloured_water, random_floors=random_floors, **dimensions)
        filename = "relief.3mf" if coloured_water else "relief.stl"
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / filename
            save(relief, path)
            content = path.read_bytes()
    # The file travels with the reply, so the server keeps no output and a page cannot download another page's file.
    return {
        "statistics": asdict(relief.statistics),
        "land": preview_mesh(relief.land),
        "water": None if relief.water is None else preview_mesh(relief.water),
        "filename": filename,
        "file": base64.b64encode(content).decode(),
    }


class Handler(BaseHTTPRequestHandler):
    def reply(self, status: HTTPStatus, content_type: str, body: bytes) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        # OpenStreetMap tile servers reject requests without a referrer.
        self.send_header("Referrer-Policy", "strict-origin-when-cross-origin")
        self.end_headers()
        self.wfile.write(body)

    def reply_json(self, status: HTTPStatus, payload: dict) -> None:
        self.reply(status, "application/json", json.dumps(payload).encode())

    def reply_error(self, status: HTTPStatus, message: str) -> None:
        self.reply_json(status, {"error": message})

    def host_is_allowed(self) -> bool:
        host, port = self.server.server_address[:2]
        if host != "127.0.0.1":
            # The server is open to the network on purpose, and its public name or proxy is not known here.
            return True
        # A foreign host name that resolves to 127.0.0.1 (DNS rebinding) would otherwise be same-origin.
        return self.headers.get("Host") in (f"127.0.0.1:{port}", f"localhost:{port}")

    def do_GET(self) -> None:
        if not self.host_is_allowed():
            self.reply_error(HTTPStatus.FORBIDDEN, "Open this page through 127.0.0.1 or localhost.")
        elif self.path == "/":
            page = PAGE.read_text().replace("__LIMITS__", json.dumps(LIMITS))
            self.reply(HTTPStatus.OK, "text/html; charset=utf-8", page.encode())
        else:
            self.reply_error(HTTPStatus.NOT_FOUND, "Not found.")

    def do_POST(self) -> None:
        # Other websites cannot send this content type without a preflight request, which this server does not answer.
        if not self.host_is_allowed() or self.headers.get("Content-Type") != "application/json":
            self.reply_error(HTTPStatus.FORBIDDEN, "Request refused.")
            return
        if self.path != "/generate":
            self.reply_error(HTTPStatus.NOT_FOUND, "Not found.")
            return
        try:
            result = build(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
        except InvalidInputError as error:
            self.reply_error(HTTPStatus.BAD_REQUEST, str(error))
        except MapServerBusyError:
            traceback.print_exc()
            self.reply_error(HTTPStatus.SERVICE_UNAVAILABLE, "The OpenStreetMap server is busy. Wait a minute, then generate again.")
        except Exception as error:
            self.reply_error(
                HTTPStatus.INTERNAL_SERVER_ERROR,
                f"Generation failed ({type(error).__name__}). The terminal running server.py shows the details.",
            )
            raise
        else:
            self.reply_json(HTTPStatus.OK, result)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1", help="use 0.0.0.0 to allow other devices on the network")
    parser.add_argument("--port", type=int, default=8655)
    options = parser.parse_args()
    with ThreadingHTTPServer((options.host, options.port), Handler) as server:
        print(f"http://{options.host}:{server.server_address[1]}/", flush=True)
        server.serve_forever()


if __name__ == "__main__":
    main()
