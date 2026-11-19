#!/bin/bash
# Prints one release's notes from a Keep a Changelog file: the lines under its `## [X.Y.Z]` heading, up to the next
# `## [` heading, without the heading and without the link definitions that close the file. The release workflow uses
# it for the body of the draft GitHub Release.
# Usage: changelog-section.sh X.Y.Z [CHANGELOG.md]
# Exit status: 0 notes printed; 1 the file has no notes for that version; 2 the version is not a plain X.Y.Z or the file
# is missing.
set -eu

version=${1-}
file=${2:-CHANGELOG.md}

if ! [[ "$version" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
  echo "changelog-section: '$version' is not a plain X.Y.Z version" >&2
  exit 2
fi
if [ ! -f "$file" ]; then
  echo "changelog-section: $file is not a file" >&2
  exit 2
fi

# index() is a literal prefix test, so `## [0.1.0]` is not `## [0.1.01]` or `## [0.1.0-rc1]`.
notes=$(awk -v heading="## [$version]" '
  index($0, "## [") == 1 { if (found) exit; found = (index($0, heading) == 1); next }
  found && /^\[[^]]*\]: / { next }
  found { print }
' "$file" | sed '/./,$!d')

if [ -z "$notes" ]; then
  echo "changelog-section: $file has no notes for $version" >&2
  exit 1
fi
printf '%s\n' "$notes"
