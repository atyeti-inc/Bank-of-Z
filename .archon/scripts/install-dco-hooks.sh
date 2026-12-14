#!/usr/bin/env bash
set -euo pipefail

TARGET_DIR="${1:-.}"

if [ ! -d "$TARGET_DIR" ]; then
    echo "install-dco-hooks: Target directory does not exist: $TARGET_DIR" >&2
    exit 1
fi

if ! git -C "$TARGET_DIR" rev-parse --is-inside-work-tree >/dev/null 2>&1 && \
   ! git -C "$TARGET_DIR" rev-parse --git-dir >/dev/null 2>&1; then
    echo "install-dco-hooks: Not a git repository." >&2
    exit 1
fi

HOOKS_DIR="$(git -C "$TARGET_DIR" rev-parse --git-path hooks)"
if [[ "$HOOKS_DIR" != /* ]]; then
    HOOKS_DIR="$TARGET_DIR/$HOOKS_DIR"
fi

mkdir -p "$HOOKS_DIR"
HOOK_FILE="$HOOKS_DIR/prepare-commit-msg"

cat << 'EOF' > "$HOOK_FILE"
#!/usr/bin/env bash
set -euo pipefail

COMMIT_MSG_FILE="$1"
COMMIT_SOURCE="${2:-}"
COMMIT_SHA="${3:-}"

if [[ "$COMMIT_SOURCE" == "merge" ]]; then
    exit 0
fi

NAME="$(git config user.name 2>/dev/null || true)"
EMAIL="$(git config user.email 2>/dev/null || true)"

if [[ -z "$NAME" || -z "$EMAIL" ]]; then
    if GIT_IDENT="$(git var GIT_AUTHOR_IDENT 2>/dev/null)"; then
        NAME="${GIT_IDENT% <*}"
        EMAIL="${GIT_IDENT#*<}"
        EMAIL="${EMAIL%> *}"
    fi
fi

if [[ -n "$NAME" && -n "$EMAIL" ]]; then
    git interpret-trailers --in-place --if-exists doNothing --trailer "Signed-off-by: $NAME <$EMAIL>" "$COMMIT_MSG_FILE"
fi
EOF

chmod 755 "$HOOK_FILE"
echo "install-dco-hooks: Successfully installed prepare-commit-msg hook in $HOOKS_DIR"
