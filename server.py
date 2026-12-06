#!/usr/bin/env python3
"""Entrypoint for XiangQi-Server (delegates to app.main)."""

from app.main import create_app, main

if __name__ == "__main__":
    main()
