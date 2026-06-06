#!/usr/bin/env bash
# PostToolUse hook: auto-format a file after Claude writes it.
# (This is the version the user says "never runs".)
FILE="$1"
case "$FILE" in
  *.js|*.ts|*.jsx|*.tsx) prettier --write "$FILE" ;;
  *.py) black "$FILE" ;;
esac
exit 0
