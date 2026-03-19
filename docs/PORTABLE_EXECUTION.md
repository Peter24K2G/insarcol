# Portable execution for insarcol

This project supports two portable execution paths:

1. `pipx` (recommended on Linux/macOS/WSL)
2. Docker image (`insarcol` as entrypoint)

## 1) Portable install with pipx

```bash
python3 -m pip install --user pipx
python3 -m pipx ensurepath
pipx install git+https://github.com/Peter24K2G/insarcol.git
insarcol version
```

## 2) Portable execution with Docker

Build local image:

```bash
docker build -t insarcol:0.2.0 .
```

Run CLI help:

```bash
docker run --rm insarcol:0.2.0 --help
```

Run a command with mounted workspace:

```bash
docker run --rm -it \
  -v "$PWD":/workspace \
  -w /workspace \
  insarcol:0.2.0 \
  version
```

## Notes

- Heavy processing tools (ISCE2, MintPy, GDAL) are usually managed in external conda environments.
- The portable image is intended to distribute the orchestration CLI consistently.
- Use the native HPC/WSL environment for full production processing.
