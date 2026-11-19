#!/bin/bash
# A copy of the source tree with agy unblocked (revolver/engines/agy.py BLOCKED = False), for the tests that still
# check the chain logic through the agy stub. The real tree never runs agy (tests/test_revo.sh checks that too).
# Usage: tests/unblocked_tree.sh <source root> <destination directory>
set -eu
SRC=$1; DST=$2
mkdir -p "$DST"
tar -C "$SRC" --exclude=.git --exclude=__pycache__ -cf - . | tar -C "$DST" -xf -
F="$DST/revolver/engines/agy.py"
sed -i.orig 's/^BLOCKED = True$/BLOCKED = False/' "$F"
rm -f "$F.orig"
# the gate looks at the content, not the exit code: without the line the copy would test the blocked engine
grep -qx 'BLOCKED = False' "$F" || { echo "unblocked_tree: BLOCKED = True not found in $F" >&2; exit 1; }
