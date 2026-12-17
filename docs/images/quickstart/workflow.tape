Output workflow.gif
Set Shell "bash"
Set Theme `{"background":"#282a36","foreground":"#f8f8f2","cursor":"#f8f8f2"}`
Set FontFamily "JetBrains Mono NL"
Set FontSize 18
Set Width 820
Set Height 392
Set Padding 16
Set Framerate 20
Set TypingSpeed 20ms
Set CursorBlink false

Hide
Type "source replay.sh; PS1='> '"
Enter
Type "clear"
Enter
Show

Type 'pdfextractor inspect "paper.pdf"'
Enter
Sleep 750ms

Type 'pdfextractor extract "paper.pdf"'
Enter
Sleep 900ms

Type "cat paper.md"
Enter
Sleep 3500ms
