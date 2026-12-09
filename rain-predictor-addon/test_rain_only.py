"""_rain_only: Universal Blue's translucent sub-rain echo is not rain; every opaque rain colour is (2026-12-09)."""
import types
import numpy as np
from PIL import Image
from rain_predictor import RainPredictor

px = [(206, 192, 135, 150), (170, 158, 121, 120), (0, 0, 0, 0), (193, 0, 0, 255), (0, 78, 120, 255), (81, 197, 232, 255), (255, 224, 0, 255)]
tile = Image.new("RGBA", (len(px), 1))
tile.putdata(px)
out = RainPredictor._rain_only(types.SimpleNamespace(threshold=50), tile)[0]
assert list(out[:3]) == [0, 0, 0], out          # beige haze and empty sky: no rain
assert all(v > 50 for v in out[3:]), out       # dark red, dark blue, light blue, yellow: all rain above the threshold
print("PASS test_rain_only")
