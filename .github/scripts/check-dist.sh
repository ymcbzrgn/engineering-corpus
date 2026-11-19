#!/usr/bin/env bash
# What may go to PyPI. PyPI never lets a file name be used twice, so a wrong upload cannot be taken back: this runs
# before the upload and refuses anything but the project's own wheels, of one version, and on a tag the full set of
# platforms at the tag's version.
# Usage: check-dist.sh DIST_DIR [TAG]
#   TAG  the pushed tag, `v<version>`; left out on a manual run, which publishes to TestPyPI whatever wheels it built.
set -euo pipefail

dist=${1:?usage: check-dist.sh DIST_DIR [TAG]}
tag=${2-}
# The platform tags of the wheels the release builds (the `plan` job of release.yml).
platforms=(manylinux_2_28_x86_64 manylinux_2_28_aarch64 macosx_11_0_arm64 win_amd64)

fail() {
  echo "check-dist: $*" >&2
  exit 1
}

[ -d "$dist" ] || fail "$dist is not a folder"
shopt -s nullglob dotglob
files=("$dist"/*)
wheels=("$dist"/*.whl)
[ "${#wheels[@]}" -gt 0 ] || fail "no wheels in $dist"
if [ "${#files[@]}" -ne "${#wheels[@]}" ]; then
  others=()
  for file in "${files[@]}"; do
    case $file in *.whl) ;; *) others+=("$(basename "$file")") ;; esac
  done
  fail "only wheels are published, but $dist also holds: ${others[*]}"
fi

if [ -n "$tag" ]; then
  [[ $tag =~ ^v[0-9][0-9A-Za-z.+!-]*$ ]] || fail "the tag $tag is not v<version>"
fi

versions=()
for wheel in "${wheels[@]}"; do
  name=$(basename "$wheel")
  case $name in engineering_corpus-*.whl) ;; *) fail "$name is not a wheel of engineering-corpus" ;; esac
  # {distribution}-{version}-{python tag}-{abi tag}-{platform tag}.whl
  version=$(cut -d- -f2 <<<"$name")
  [ -z "$tag" ] || [ "$version" = "${tag#v}" ] || fail "$name is version $version but the tag is $tag"
  versions+=("$version")
done
unique=$(printf '%s\n' "${versions[@]}" | sort -u)
[ "$(wc -l <<<"$unique")" -eq 1 ] || fail "the wheels are of different versions: $(tr '\n' ' ' <<<"$unique")"

if [ -n "$tag" ]; then
  for platform in "${platforms[@]}"; do
    found=0
    for wheel in "${wheels[@]}"; do
      case $wheel in *-"$platform".whl) found=1 ;; esac
    done
    [ "$found" -eq 1 ] || fail "no $platform wheel: a tag publishes all ${#platforms[@]} platforms or none"
  done
fi

for wheel in "${wheels[@]}"; do
  echo "will publish: $(basename "$wheel")"
done
