# Monthly chart with zero spending

The 1280 px and 390 px pictures show frame 149 of the same invented month in headless Chromium.
The base (60ec70e) displays $1.00. The updated component displays $0.00 with both shares at 0.0%.
The three panels in difference.png show the base, the update and their absolute pixel difference.
The 16-frame GIF shows the updated count-up staying at zero as the total appears.
These are component screenshots with stand-in frame functions and linear GIF progress, not a video render.

The four diff pictures were made with ImageMagick from the before and after pictures: 0% marks every changed
pixel, 5% ignores smaller changes. Only the first digit of the total differs at both widths.
