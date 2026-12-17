#!/bin/sh
set -eu

if [ "$#" -ne 1 ]; then
    printf 'Usage: sh %s RENDER_TOOLS_DIRECTORY\n' "$0" >&2
    exit 2
fi

assets_dir=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
tools_dir=$(realpath -- "$1")
render_dir=$(mktemp -d)
trap 'rm -rf -- "$render_dir"' EXIT
cd "$assets_dir"
cp agent.txt cli.txt replay.sh workflow.tape "$render_dir/"

fonts=/tools/packages/fonts/usr/share/fonts/truetype/jetbrains-mono
printf '127.0.0.1 localhost\n::1 localhost\n' >"$render_dir/hosts"
cat >"$render_dir/fontconfig.xml" <<EOF
<?xml version="1.0"?>
<!DOCTYPE fontconfig SYSTEM "urn:fontconfig:fonts.dtd">
<fontconfig>
  <dir>$fonts</dir>
  <cachedir>/tmp/font-cache</cachedir>
</fontconfig>
EOF

offline() {
    bwrap --unshare-all --die-with-parent --clearenv \
        --ro-bind /usr /usr --symlink usr/bin /bin --symlink usr/lib /lib \
        --symlink usr/lib64 /lib64 --ro-bind "$render_dir/hosts" /etc/hosts \
        --proc /proc --dev /dev --tmpfs /dev/shm --tmpfs /tmp \
        --dir /tmp/home --dir /tmp/runtime --chmod 0700 /tmp/runtime \
        --ro-bind "$tools_dir" /tools --bind "$render_dir" /work --chdir /work \
        --setenv HOME /tmp/home --setenv XDG_RUNTIME_DIR /tmp/runtime \
        --setenv PATH /tools/bin:/usr/bin --setenv LANG C.UTF-8 \
        --setenv FONTCONFIG_FILE /work/fontconfig.xml --setenv VHS_NO_SANDBOX 1 \
        -- "$@"
}

for demo in cli agent; do
    offline freeze "$demo.txt" --language text --theme dracula \
        --font.family 'JetBrains Mono NL' --font.file "$fonts/JetBrainsMonoNL-Regular.ttf" \
        --font.size 18 --wrap 80 --padding 16 --margin 0 \
        --output "$demo.png" </dev/null
done
offline vhs validate workflow.tape
offline vhs workflow.tape
cp "$render_dir/cli.png" "$render_dir/agent.png" "$render_dir/workflow.gif" "$assets_dir/"
