from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version("remvest")
except PackageNotFoundError:
    # Running from source without install (python -m / direct import).
    __version__ = "0.0.0.dev0"
