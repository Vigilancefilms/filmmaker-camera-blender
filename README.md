# Filmmaker Camera for Blender

**A free Blender add-on for filmmakers. Fly the camera like a game. Keep the angles you like, build a move from keyframes or record it live, then export it for ComfyUI.**

By Adam Edward Brooks

I'm a filmmaker, and I wanted to find a shot the way I would on set: walk around, look through the lens, and keep what works. Filmmaker Camera puts that in one panel with plain buttons, so you don't need to know Blender's camera controls or shortcuts.

## What it does

- **Fly** the camera with W A S D and the mouse.
- **Keep looking at** a person, so you can circle them and they stay in frame.
- **Save shots** in a list and jump back to them.
- **Keyframe a move:** set framings at different moments and the camera moves between them.
- **Record a move:** fly it live while the action plays at half speed, then play it back at normal speed.
- **Set the shot length** to anything from about a second up.
- **Export for ComfyUI:** an outline video and a first-frame picture, for driving an AI video model with your exact camera move.

## Install

1. Download [`director_camera.py`](director_camera.py).
2. In Blender, go to **Edit > Preferences > Add-ons**.
3. Open the small arrow menu at the top right, choose **Install from Disk**, and pick the file.
4. Make sure **Filmmaker Camera** is checked.

Put your mouse over the 3D view and press **N**. The panel is in the **FILMMAKER** tab.

## Use it

<img src="images/panel.png" alt="The Filmmaker Camera panel" align="right" width="260">

### 1. Fly

Click **FLY THE CAMERA**.

| Key | What it does |
|---|---|
| W A S D | Move |
| Q / E | Down / up |
| Mouse | Look around |
| Wheel | Fly faster or slower |
| 1 2 3 4 | 28, 50, 85, 135 mm lens |
| Space | Play or pause the action |
| **Left click** | **Stop and keep this framing** |
| **Right click** | **Cancel** |

Pick someone under **Keep looking at** and the camera stays pointed at them. A and D then circle them, and W and S move closer and farther. **Nobody** is free flying.

If you get lost, click **I'm lost**.

### 2. Shot length

Pick a length or type your own. **Start here** and **End here** trim the shot to the moment on screen.

Lengths snap to the nearest one the MiniMax H3 video model accepts, so 5 seconds becomes 5.2 at 24 fps.

### 3. Camera move

**Keyframes**

1. Fly to your opening framing, left click, then **ADD KEYFRAME**.
2. Drag **Moment** to where the camera should arrive.
3. Fly to the next framing, left click, then **ADD KEYFRAME**.
4. **PLAY**.

- **Smooth** eases in and out. **Steady** keeps one speed. **Handheld** adds a little shake.
- The arrows next to a keyframe move it earlier or later.
- Click a lens while you're on a keyframe to zoom during the move.
- To circle someone, keep the same person picked for every keyframe. The camera takes the shorter way around, so add a few keyframes for a full circle.

**Record**

Click **RECORD MY MOVE**, wait for the countdown, and fly. Left click stops early.

### 4. Send to ComfyUI

The first time, click **CHOOSE FOLDER** and pick ComfyUI's `input` folder. After that, **MAKE COMFY FILES** creates:

| File | What it's for |
|---|---|
| `..._OUTLINES.mp4` | White outlines on black, for a Canny or edge ControlNet |
| `..._FRAME1.png` | The first frame at double size, to turn into your finished-looking first frame |
| `..._grey_preview.mp4` | A plain preview, saved with your Blender file |

You can use everything else in the panel without ComfyUI.

## Set up your scene

- **People** are found by their skeleton. The armature needs a bone named `chest`, `head` or `mixamorig:Spine2`, so Daz Genesis and Mixamo characters work. The button uses the armature's name, so `Julie_Rig` shows up as **Julie**.
- **Walls and floors need lines.** Give floor seams, panels and door frames a different **viewport color** from what's next to them. The outlines come from those colors, and they're what shows the camera moving.

## Good to know

- This is an early version. It has only been tested on Blender 5.2.1 on Windows.
- A 15 second export took about 2 minutes on my PC. Blender is busy while it runs, and Esc stops it.
- Your shots and moves live in your Blender file, so save often.

If something breaks, open an issue and tell me your Blender version and what you clicked.

## License

[GNU GPL v3](LICENSE). Free to use, change and share.
