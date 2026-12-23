"""
utils.gis
---------
Independent India GIS database for Jarvis Maps AI (GIS phase P1).

- Its own SQLite file, jarvis_gis.db, under %LOCALAPPDATA%\\JarvisMapsAI\\GIS\\ (also in
  development; override with JARVIS_GIS_DIR). It never opens jarvis_maps.db.
- Never imports utils.db_handler, tkinter, GeoPandas or GDAL. Runtime dependencies are only
  the standard library, sqlite3 (RTree + FTS5), Shapely and PyProj.
- Imports run in a separate staging database per run and are copied into the live database
  in one transaction, after a backup, only when the run has been validated.

Nothing in the existing application imports this package yet (no behaviour change).

Modules in P1:
  gis_config              paths, path guards, CRS constants
  gis_database            schema, connections, integrity checks, backup and restore
  geometry_handler        WKB <-> Shapely, bounding boxes, validity (flagged, never silent)
  coordinate_transformer  PyProj transforms, UTM zone choice, geodesic area / length
  gis_repository          writing features (bbox from geometry) and reading active features
  spatial_engine          RTree candidates + exact Shapely checks
  gis_search              FTS5 name search over active runs
  gis_importer            source registry, runs, staging, activation, rollback, purge, CLI

Modules in P2 (Delhi administrative boundaries):
  gis_validator           attribute, geometry, hierarchy, coverage, overlap, name checks
  gis_deduplication       duplicate detection (reuses utils.area_dedup.name_key - the only
                          application module this package imports; standard library only)
  admin_importer          stages and validates a state's verified OSM admin boundaries

Modules in P3 (Delhi localities):
  locality_resolver       geometry assembly from Overpass data, OSM types and names, district /
                          containment / nearest / same-as relationships (extends
                          utils.locality_resolver and reuses its limits)
  locality_importer       stages and validates a preserved OSM locality download
  (download: tools/fetch_osm_localities.py; comparison: tools/compare_gis_localities.py)

Later stages: gis_exporter, gis_coverage.
"""

SCHEMA_VERSION = 1
