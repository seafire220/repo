#!/bin/bash
# Sets up the release desk on a Mac, in one go (docs/32-updates.md, "The release desk"). Paste this line into
# Terminal (Applications, Utilities, Terminal) and press Return:
#
#   /bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/seafire220/repo/main/device/release-desk/setup-mac.sh)"
#
# It puts a copy of the project in ~/companion-project (or brings the copy there up to date), makes sure publishing
# has what it needs (Apple's developer tools, for git and Python 3; GitHub's command-line tool, gh, signed in; your
# signing key), and puts a "Release desk" shortcut on your Desktop. It changes nothing else, and is safe to run
# again at any time: run it again to bring everything up to date.
set -u
PROJECT_URL="https://github.com/seafire220/repo.git"
FOLDER="${COMPANION_PROJECT:-$HOME/companion-project}"
KEY_DIR="$HOME/companion-signing"
KEY="$KEY_DIR/update-key-private.pem"
TOOLS="$HOME/.companion-tools"
export PATH="$TOOLS/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"

bold() { printf '\n\033[1m%s\033[0m\n' "$*"; }
ok() { printf '  \033[32m✓\033[0m %s\n' "$*"; }
note() { printf '  %s\n' "$*"; }
stop() { printf '  \033[31m✗\033[0m %s\n\n' "$*"; exit 1; }

if [ "$(uname -s)" != Darwin ]; then
  stop "This is for a Mac. On Windows or Linux: git clone $PROJECT_URL, then open device/release-desk/start.bat (or start.sh)."
fi
printf '\033[1mSetting up the release desk\033[0m (a few minutes the first time; safe to run again)\n'

bold "1 of 5  Apple's developer tools (git and Python 3)"
if ! xcode-select -p >/dev/null 2>&1 || ! git --version >/dev/null 2>&1; then
  note "They are not installed yet. A window opens asking to install them: choose Install, and wait until it is done."
  xcode-select --install >/dev/null 2>&1
  stop "When that has finished, run this again (in Terminal: press the Up arrow, then Return)."
fi
ok "$(git --version), $(python3 --version 2>&1)"

bold "2 of 5  The project, in $FOLDER"
if [ -d "$FOLDER/.git" ]; then
  if git -C "$FOLDER" pull --ff-only --quiet origin main 2>/dev/null; then
    ok "Up to date"
  else
    note "It could not be brought up to date (are you online? does it have changes of its own?), so it is left as it is."
  fi
elif [ -e "$FOLDER" ]; then
  stop "$FOLDER is there already, but is not a copy of the project: rename it or move it away, then run this again."
else
  git clone --quiet "$PROJECT_URL" "$FOLDER" || stop "It could not be downloaded. Are you online?"
  ok "Downloaded"
fi

bold "3 of 5  GitHub's command-line tool (gh), signed in"
if ! command -v gh >/dev/null 2>&1; then
  if command -v brew >/dev/null 2>&1; then
    note "Installing it with Homebrew..."
    brew install gh >/dev/null || stop "Homebrew could not install it."
  else
    note "Downloading it from GitHub, into $TOOLS (no password needed)..."
    case "$(uname -m)" in arm64) chip=arm64 ;; *) chip=amd64 ;; esac     # Apple silicon, or Intel
    url="$(curl -fsSL https://api.github.com/repos/cli/cli/releases/latest | python3 -c '
import json, sys
want = "_macOS_%s.zip" % sys.argv[1]
print(next(a["browser_download_url"] for a in json.load(sys.stdin)["assets"] if a["name"].endswith(want)))' "$chip")" \
      || stop "Its download could not be found. Install it from https://cli.github.com instead, then run this again."
    work="$(mktemp -d)" || stop "No room to download it."
    if curl -fsSL "$url" -o "$work/gh.zip" && unzip -q "$work/gh.zip" -d "$work" && mkdir -p "$TOOLS/bin" &&
        cp "$work"/gh_*/bin/gh "$TOOLS/bin/gh"; then
      chmod 755 "$TOOLS/bin/gh"
    else
      stop "It could not be downloaded. Install it from https://cli.github.com instead, then run this again."
    fi
    case "$work" in /tmp/*|/var/folders/*|/private/*) rm -rf -- "$work" ;; esac
  fi
fi
ok "$(gh --version | head -n 1)"
if ! gh auth status >/dev/null 2>&1; then
  note "Now signing in to GitHub. Answer its questions: GitHub.com, HTTPS, and 'Login with a web browser'; it shows a"
  note "code to type into the page it opens."
  gh auth login --hostname github.com --git-protocol https --web || stop "Not signed in. Run this again to try once more."
fi
ok "Signed in to GitHub as $(gh api user --jq .login 2>/dev/null)"

bold "4 of 5  Your signing key"
if [ ! -f "$KEY" ]; then
  found="$(mdfind -name update-key-private.pem 2>/dev/null | grep -v "^$KEY_DIR/" | head -n 1)"
  if [ -n "$found" ]; then
    printf '  Found a signing key at %s.\n  Copy it to %s, where the desk looks for it? [Y/n] ' "$found" "$KEY_DIR"
    read -r answer
    case "$answer" in
      n|N|no|No) ;;
      *) mkdir -p "$KEY_DIR" && chmod 700 "$KEY_DIR" && cp "$found" "$KEY" && chmod 600 "$KEY" && ok "Copied" ;;
    esac
  fi
fi
if [ -f "$KEY" ]; then
  if python3 "$FOLDER/device/release.py" check --key "$KEY" >/dev/null 2>&1; then
    ok "Found, and it is the project's key ($KEY). Keep a backup of it somewhere safe."
  else
    note "$KEY is not the project's key, so devices would refuse what it signs. In Terminal,"
    note "python3 $FOLDER/device/release.py check says more; the desk says so too."
  fi
else
  note "Not found on this Mac. It is a file named update-key-private.pem, made when the updates were set up. The desk"
  note "works without it but cannot sign: put it in $KEY_DIR when you have it (the desk can also be told where it is)."
fi

bold "5 of 5  The Release desk on your Desktop"
SHORTCUT="$HOME/Desktop/Release desk.command"
cat > "$SHORTCUT" <<EOF
#!/bin/bash
# Opens the release desk. Made by the project's setup-mac.sh; run that again to bring everything up to date.
export PATH="$TOOLS/bin:/opt/homebrew/bin:/usr/local/bin:\$PATH"
exec "$FOLDER/device/release-desk/start-mac.command"
EOF
chmod 755 "$SHORTCUT"
ok "Double-click \"Release desk\" on your Desktop to open it."

printf '\n\033[1mAll set.\033[0m Open the release desk now? [Y/n] '
read -r answer
case "$answer" in
  n|N|no|No) printf '\n' ;;
  *) open "$SHORTCUT" ;;
esac
