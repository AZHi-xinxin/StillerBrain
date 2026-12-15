"""Compatibility entry point for the StillerBrain gateway."""

if __name__ == "__main__":
    from stillerbrain_gateway.server import main

    main()
else:
    from . import _alias

    _alias("server")
