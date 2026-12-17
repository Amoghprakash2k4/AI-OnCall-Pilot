# Records docs/demo.gif with VHS (https://github.com/charmbracelet/vhs).
#   brew install vhs          # also installs ttyd and ffmpeg
#   make up                    # stack running and quiet
#   vhs scripts/demo.tape      # ~4 min of real time; the GIF is sped up below
#
# It runs the real thing (live stack, live LLM), so the output differs a little each time.

Output docs/demo.gif
Set Shell zsh
Set FontSize 15
Set Width 1300
Set Height 800
Set Theme "Catppuccin Mocha"
Set TypingSpeed 40ms
Set PlaybackSpeed 4.0

Hide
Type "cd ~/Documents/AI_On_Call_Pilot && setopt interactivecomments && export PS1='%F{cyan}oncall-copilot%f $ ' && clear" Enter
Sleep 1s
Show

Type "# payment-service is fine. Break it:" Enter
Type "make inject F=payment_down ARGS=--keep" Enter
Wait+Screen@240s /FIRING/
Sleep 2s

Type "clear" Enter
Type "# the alert is on the gateway, two hops away. Let the agent handle it:" Enter
Type "make incident A=HighErrorRate S=gateway-service" Enter
Wait+Screen@300s /Approve now\?/
Sleep 3s
Type "y" Enter
Wait+Screen@600s /audit trail:/
Sleep 6s

Type "clear" Enter
Type "head -22 $(ls -td incidents/*/ | head -1)rca.md" Enter
Sleep 8s
