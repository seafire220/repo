#!/bin/bash
# A card-image build's release, made when the build starts (docs/32-updates.md, "Working on a branch").
#
#   device/release-draft.sh start TAG TITLE          in the build's first minute: make the draft release TAG,
#                                                     unless there is one (an error if TAG is published already);
#                                                     the step's outputs say made=true|false and its id
#   device/release-draft.sh notes TAG FILE [always]  set its notes from FILE: over the placeholder only, unless
#                                                     "always" (when several builds add to one release)
#   device/release-draft.sh add-notes TAG MARK FILE  add FILE to its notes, unless they hold MARK already (an
#                                                     image joining another's release: its own paragraph)
#   device/release-draft.sh drop-if-empty TAG        after a failed build: take the draft away if nothing was
#                                                     added to it
#
# Why at the start: a release made at the end of a build names the commit the build began from, and if a change
# to the build workflows reached main in between, GitHub does not let a build's own token make it ("Resource not
# accessible by integration"). Made at the start, while main is still that commit, it is safe, and the end of the
# build only adds its files to it. Needs gh, python3, GH_TOKEN, GITHUB_REPOSITORY and GITHUB_SHA, as a workflow
# has them.
set -euo pipefail
PLACEHOLDER="This release is being built: its files and notes come when the build is done."
repo="${GITHUB_REPOSITORY:?GITHUB_REPOSITORY is not set}"

find_release() {   # "id draft files" of the release tagged $1, or nothing
  gh api "repos/$repo/releases?per_page=100" | python3 -c '
import json, sys
for r in json.load(sys.stdin):
    if r.get("tag_name") == sys.argv[1]:
        print(r["id"], "true" if r.get("draft") else "false", len(r.get("assets") or []))
        break' "$1"
}

oldest_release() {   # the id of the first-made release tagged $1, or nothing
  gh api "repos/$repo/releases?per_page=100" | python3 -c '
import json, sys
ids = sorted(r["id"] for r in json.load(sys.stdin) if r.get("tag_name") == sys.argv[1])
print(ids[0] if ids else "")' "$1"
}

case "${1:-}" in
  start)
    tag="$2"
    title="$3"
    found="$(find_release "$tag")"
    if [ -n "$found" ]; then
      read -r id draft _ <<< "$found"
      if [ "$draft" != true ]; then
        echo "::error::$tag is already published: give this build a new version."
        exit 1
      fi
      echo "The draft $tag is there already (another build of this version made it); this build adds to it."
      printf 'made=false\nid=%s\n' "$id" >> "${GITHUB_OUTPUT:-/dev/null}"
      exit 0
    fi
    mine="$(gh api -X POST "repos/$repo/releases" -f tag_name="$tag" -f target_commitish="${GITHUB_SHA:?GITHUB_SHA is not set}" \
        -f name="$title" -f body="$PLACEHOLDER" -F draft=true -f make_latest=false --jq .id)"
    # Both editions of a version started at the same moment may each have made one: the first-made one stays.
    # (GitHub's list of releases can take a moment to show a new one; this never takes away the first-made.)
    first="$(oldest_release "$tag")"
    if [ -n "$first" ] && [ "$first" != "$mine" ]; then
      gh api -X DELETE "repos/$repo/releases/$mine" >/dev/null
      echo "Another build of this version made its draft at the same moment; this build adds to that one."
      printf 'made=false\nid=%s\n' "$first" >> "${GITHUB_OUTPUT:-/dev/null}"
      exit 0
    fi
    echo "Made the draft release $tag; what this build makes goes on it when it is done."
    printf 'made=true\nid=%s\n' "$mine" >> "${GITHUB_OUTPUT:-/dev/null}"
    ;;
  notes)
    tag="$2"
    file="$3"
    found="$(find_release "$tag")"
    if [ -z "$found" ]; then
      echo "::error::There is no release $tag."
      exit 1
    fi
    read -r id _ _ <<< "$found"
    body="$(gh api "repos/$repo/releases/$id" | python3 -c 'import json, sys; print(json.load(sys.stdin).get("body") or "")')"
    if [ "${4:-}" = always ] || [ -z "$body" ] || [ "$body" = "$PLACEHOLDER" ]; then
      # With its tag: an edit that leaves the tag out takes a draft's tag away ("untagged-...").
      gh api -X PATCH "repos/$repo/releases/$id" -f tag_name="$tag" -F "body=@$file" >/dev/null
    fi
    ;;
  add-notes)
    tag="$2"
    mark="$3"
    file="$4"
    found="$(find_release "$tag")"
    if [ -z "$found" ]; then
      echo "::error::There is no release $tag."
      exit 1
    fi
    read -r id _ _ <<< "$found"
    body="$(gh api "repos/$repo/releases/$id" | python3 -c 'import json, sys; print(json.load(sys.stdin).get("body") or "")')"
    case "$body" in
      *"$mark"*) ;;
      *)
        printf '%s\n\n%s\n' "$body" "$(cat "$file")" > "$file.whole"
        gh api -X PATCH "repos/$repo/releases/$id" -f tag_name="$tag" -F "body=@$file.whole" >/dev/null
        ;;
    esac
    ;;
  drop-if-empty)
    tag="$2"
    found="$(find_release "$tag")"
    [ -n "$found" ] || exit 0
    read -r id draft files <<< "$found"
    if [ "$draft" = true ] && [ "$files" = 0 ]; then
      gh api -X DELETE "repos/$repo/releases/$id" >/dev/null
      echo "Took away the empty draft $tag."
    fi
    ;;
  *)
    echo "usage: release-draft.sh start TAG TITLE | notes TAG FILE [always] | add-notes TAG MARK FILE | drop-if-empty TAG" >&2
    exit 2
    ;;
esac
