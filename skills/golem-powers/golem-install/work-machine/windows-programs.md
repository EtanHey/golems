# Windows programs for the work machine

Use PowerShell for the install commands. Start with the essentials in order and skip apps already installed. Choose the company-approved browser, password manager, and coding provider.

## Install first

| Order | Windows program | What it covers | Install and source |
| --- | --- | --- | --- |
| 1 | Google Chrome | Browser in place of Helium. Use Chrome if approved. | `winget install --id Google.Chrome -e` ([manifests](https://github.com/microsoft/winget-pkgs/tree/master/manifests/g/Google/Chrome)) |
| 1 | Microsoft Edge | Browser alternative. Use the copy already on the machine if available. | `winget install --id Microsoft.Edge -e` ([manifests](https://github.com/microsoft/winget-pkgs/tree/master/manifests/m/Microsoft/Edge)) |
| 1 | 1Password | Password manager. Add the [browser extension](https://1password.com/downloads/browser-extension/) for autofill. | `winget install --id AgileBits.1Password -e` ([manifests](https://github.com/microsoft/winget-pkgs/tree/master/manifests/a/AgileBits/1Password)) |
| 2 | T3 Code | Agent workspace. WinGet installs the stable desktop build. For Nightly, choose the x64 or ARM64 `.exe` from an official nightly in [T3 Code releases](https://github.com/pingdotgg/t3code/releases). | `winget install --id T3Tools.T3Code -e` ([manifests](https://github.com/microsoft/winget-pkgs/tree/master/manifests/t/T3Tools/T3Code)) |
| 3 | Hex | Local dictation and transcription history in place of VoiceBar. | No winget package found in the public manifest repo. Install from [Hex for Windows](https://anoma.ly/hex/windows). |
| 4 | PowerToys | Launcher, window layouts, and key remapping. Open Command Palette to launch apps, FancyZones to arrange windows, and Keyboard Manager to remap keys or shortcuts. | `winget install --id Microsoft.PowerToys -e` ([manifests](https://github.com/microsoft/winget-pkgs/tree/master/manifests/m/Microsoft/PowerToys)) |
| 4 | Raycast for Windows | Launcher alternative to PowerToys. | No winget package found in the public manifest repo. Install from [Raycast for Windows](https://www.raycast.com/windows) using its official install instructions. |
| 5 | Windows Terminal | Tabbed terminal in place of iTerm. Use PowerShell for native Windows work. | `winget install --id Microsoft.WindowsTerminal -e` ([manifests](https://github.com/microsoft/winget-pkgs/tree/master/manifests/m/Microsoft/WindowsTerminal)) |
| 6 | Git for Windows | Git CLI. | `winget install --id Git.Git -e` ([manifests](https://github.com/microsoft/winget-pkgs/tree/master/manifests/g/Git/Git)) |
| 7 | Node.js LTS | Node and npm. The kit requires Node 20 or later. | `winget install --id OpenJS.NodeJS.LTS -e` ([manifests](https://github.com/microsoft/winget-pkgs/tree/master/manifests/o/OpenJS/NodeJS/LTS)) |
| 8 | GitHub CLI | GitHub PRs and CI from the terminal. Sign in with the work account if the company uses GitHub. | `winget install --id GitHub.cli -e` ([manifests](https://github.com/microsoft/winget-pkgs/tree/master/manifests/g/GitHub/cli)) |
| 9 | Cursor | Code editor. | `winget install --id Anysphere.Cursor -e` ([manifests](https://github.com/microsoft/winget-pkgs/tree/master/manifests/a/Anysphere/Cursor)) |

After installing the essentials, open T3 Code and set up an approved coding agent under **Settings → Providers**. Starting a thread requires an installed, authenticated provider. [T3 Code installation guide](https://github.com/pingdotgg/t3code/blob/main/docs/user/install.md)

Press **Win+V** to open Windows clipboard history. Turn it on if company policy allows. Win+V is built into Windows and works with either launcher. [Windows clipboard history](https://www.microsoft.com/en-us/windows/learning-center/how-to-use-clipboard-history-in-windows-11), [PowerToys utilities](https://learn.microsoft.com/en-us/windows/powertoys/)

### Set Hex history retention

1. In Hex, open the **History** pane. In its header, open the retention menu (shown as **kept 7 days** with default settings) and choose **Forever** to keep transcript text on the work machine. Dictate a short test sentence and find it in History. [Hex changelog](https://anoma.ly/hex/changelog)
2. To keep the dictation audio as well, turn on **Settings → Labs → Keep recordings** if company policy allows. Hex documents this toggle for Windows in version 3.6.1 and later. It is off by default. [Hex Keep recordings](https://anoma.ly/hex/labs/keep-recordings)

## Add as needed

| Category | Windows program | Use | Install and source |
| --- | --- | --- | --- |
| Browser testing | Chrome Beta | Separate browser for pre-release testing. | `winget install --id Google.Chrome.Beta -e` ([manifests](https://github.com/microsoft/winget-pkgs/tree/master/manifests/g/Google/Chrome/Beta)) |
| Notes | Obsidian | Local notes. Keep company notes on the work machine. | `winget install --id Obsidian.Obsidian -e` ([manifests](https://github.com/microsoft/winget-pkgs/tree/master/manifests/o/Obsidian/Obsidian)) |
| Linux development | Windows Subsystem for Linux (WSL) | Only if company policy allows. The kit runs in native Windows. For first-time setup and a distro, follow [Microsoft's WSL guide](https://learn.microsoft.com/en-us/windows/wsl/install). | `winget install --id Microsoft.WSL -e` ([manifests](https://github.com/microsoft/winget-pkgs/tree/master/manifests/m/Microsoft/WSL)) |
| AI chat | ChatGPT | Only if company policy allows. Use the approved account. | `winget install --id OpenAI.ChatGPT -e` ([manifests](https://github.com/microsoft/winget-pkgs/tree/master/manifests/o/OpenAI/ChatGPT)) |
| AI chat | Claude | Only if company policy allows. Use the approved account. | `winget install --id Anthropic.Claude -e` ([manifests](https://github.com/microsoft/winget-pkgs/tree/master/manifests/a/Anthropic/Claude)) |
| AI chat | Grok | Only if company policy allows. Use the web app for Grok chat. | Open [Grok](https://grok.com/). |
| Messaging | Telegram Desktop | Only if company policy allows. | `winget install --id Telegram.TelegramDesktop -e` ([manifests](https://github.com/microsoft/winget-pkgs/tree/master/manifests/t/Telegram/TelegramDesktop)) |
| Messaging | WhatsApp | Only if company policy allows. | No winget package found in the public manifest repo. Install from [WhatsApp's Microsoft Store listing](https://apps.microsoft.com/detail/9NKSQGP7F2NH). |
| Capture | Snipping Tool | Screenshots. Press **Win+Shift+S**. | Built into Windows. [Microsoft Support](https://support.microsoft.com/en-us/windows/apps/use-snipping-tool-to-capture-screenshots) |
| Recording | OBS Studio | Only if company policy allows. For advanced screen recording. | `winget install --id OBSProject.OBSStudio -e` ([manifests](https://github.com/microsoft/winget-pkgs/tree/master/manifests/o/OBSProject/OBSStudio)) |
| Networking | Tailscale | Only if company policy allows. Use a company-approved network. | `winget install --id Tailscale.Tailscale -e` ([manifests](https://github.com/microsoft/winget-pkgs/tree/master/manifests/t/Tailscale/Tailscale)) |
| Display | Windows display settings | Brightness, scaling, and display arrangement in place of Mac display utilities. External monitor controls vary by hardware. | Built into Windows. Open **Settings → System → Display**. |

## No equivalent

- **VoiceLayer.** Hex covers dictation and local transcript history. VoiceLayer's agent voice I/O and workflows have no direct replacement here.
- **BrainLayer and BrainBar.** No supported Windows build. Use no agent memory store in week one and keep company data on the work machine. Leave connections to personal memory services off.
- **cmux.** Use Windows Terminal for terminal tabs and T3 Code for agent threads. cmux's integrated workspace controls have no direct replacement here.
- **AlDente and Karabiner-Elements.** Battery charge limits depend on the PC vendor and model. PowerToys Keyboard Manager covers basic key and shortcut remapping.

## Verification

Proof: none needed (docs)

Verified on 7 December 2026. The tables link the public `microsoft/winget-pkgs` manifest directory for each command. A versioned YAML manifest in each directory confirms the exact `PackageIdentifier`, and every cited URL returned HTTP 200 after redirects. Verification covered manifests and vendor documentation. Windows installation and Hex dictation were untested.
