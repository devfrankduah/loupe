# What ClusterFuzzLite builds loupe's fuzz targets in, each week, from .github/workflows/security.yml. The image is
# Google's, with Atheris and PyInstaller in it.
FROM gcr.io/oss-fuzz-base/base-builder-python:v1@sha256:a90e015e403ee65634d35172325978698c2547af67d04d1dc2fd92b621da8059

COPY . $SRC/loupe
COPY .clusterfuzzlite/build.sh $SRC/build.sh
WORKDIR $SRC/loupe
