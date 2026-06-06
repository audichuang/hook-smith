#!/usr/bin/env bash
# PreToolUse hook meant to block dangerous bash commands.
INPUT=$(cat)
CMD=$(echo "$INPUT" | sed -n 's/.*"command"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p')

for bad in "rm -rf /" "mkfs" ":(){ :|:& };:"; do
  case "$CMD" in
    *"$bad"*)
      echo "{\"decision\": \"block\", \"reason\": \"blocked dangerous command: $bad\"}"
      exit 0
      ;;
  esac
done
exit 0
