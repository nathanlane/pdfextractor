# Source in the VHS shell. Replay the recorded CLI output and materialize
# the synthetic Markdown excerpt so the final `cat` reads a local file.
pdfextractor() {
    case "$*" in
        'inspect paper.pdf'|'extract paper.pdf') ;;
        *) printf 'Unsupported replay command\n' >&2; return 2 ;;
    esac

    sed -n "/^> pdfextractor $1 \"paper\.pdf\"\$/,/^> / { /^> /d; p; }" cli.txt

    if [ "$1" = extract ]; then
        sed '1,/^> cat paper\.md$/d' cli.txt >paper.md
    fi
}
