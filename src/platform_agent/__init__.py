"""Forge, an AI platform engineering agent: a local MCP server for platform engineering work."""

import shlex
import sys
from pathlib import Path

__version__ = "0.7.0"

# The full path, because the command is not on the user's PATH.
EXECUTABLE = str(Path(sys.executable).parent / "platform-agent")
COMMAND = shlex.quote(EXECUTABLE)
