<img width="150" src="logo.svg">

# JD CNC G-code Generator

An Inkscape extension that turns SVG drawings into G-code for the JD foam-board CNC (Marlin), with cutting and scoring passes, a live preview and a settings dialog.

## Install

1. Copy this folder into Inkscape's user extensions directory (Inkscape: *Edit > Preferences > System > User extensions*).
2. Restart Inkscape. The extension appears under *Extensions > JD CNC > Gcode Generator*.

Requires Inkscape 1.x and PyGObject with GTK 3.

## Use

1. Draw your design. **Black stroke = cut, red stroke = score.** Rectangles, circles, lines and paths inside groups all work.
2. Select the objects and run the extension.
3. Check the preview (drag the design to move it, scroll to zoom, middle-drag to pan), adjust settings, then export.

| Shortcut | Action |
| --- | --- |
| Ctrl+G | Generate G-code |
| Ctrl+E | Export G-code (native KDE save dialog, with an eject button for USB drives) |
| Ctrl+0 | Fit view |

The dashed red outline in the preview is the safety margin; generation fails with a clear message if anything falls outside it.

## Settings

Settings are saved automatically to `~/.config/inkscape/extensions/JD_CNC_Gcode_Generator/`. Export stays greyed out until you press Generate after any change. Type exact coordinates under the preview to move the design (the preview turns red if it leaves the cutting area). Start and end G-code templates support `{placeholders}` for any setting (for example `{servo_travel}`); other braces are left untouched.
