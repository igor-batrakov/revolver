#!/bin/bash
# A copy of the source tree (without .git) with the agy kill switch set explicitly
# (revolver/engines/agy.py BLOCKED = True|False, default False): the chain scenarios run with agy allowed whatever the
# switch says in the source, scenario 52 of tests/test_revo.sh checks the switch itself on a blocked copy.
# Usage: tests/tree_copy.sh <source root> <destination directory> [True|False]
set -eu
SRC=$1; DST=$2; VAL=${3:-False}
case $VAL in True|False) ;; *) echo "tree_copy: True or False, not $VAL" >&2; exit 2 ;; esac
mkdir -p "$DST"
tar -C "$SRC" --exclude=.git --exclude=__pycache__ -cf - . | tar -C "$DST" -xf -
F="$DST/revolver/engines/agy.py"
sed -i.orig -E "s/^BLOCKED = (True|False)\$/BLOCKED = $VAL/" "$F"
rm -f "$F.orig"
# the gate looks at the content, not the exit code: without the line the copy would test the wrong switch
grep -qx "BLOCKED = $VAL" "$F" || { echo "tree_copy: no BLOCKED line in $F" >&2; exit 1; }
