# What ClusterFuzzLite builds loupe's fuzz targets in, each week, from .github/workflows/security.yml. The image is
# Google's, with Atheris and PyInstaller in it.
FROM gcr.io/oss-fuzz-base/base-builder-python:v1@sha256:be0166607ec9ef59ed41f4e5d6f47be3eba59ff26660f13881c39058bcaf680b

COPY . $SRC/loupe
COPY .clusterfuzzlite/build.sh $SRC/build.sh
WORKDIR $SRC/loupe
