"""Build a local HSI cube and save its simplified preview."""
from pathlib import Path

from PIL import Image

from services.hsi.builder import BuilderParams, HyperDevice, ROI, build_cube
from services.hsi.color import synthesize_rgb
from services.hsi.formats import save_cube


if __name__ == "__main__":
    params = BuilderParams(HyperDevice(
        roi=ROI(top_left=(0, 100), bottom_right=(2048, 220)),
        wavelengths=[400 + index * 600 / 119 for index in range(120)],
        frame_orientation="h",
    ))
    cube = build_cube(Path("test_data/build/source/uav_flight/example.avi"), "video", params)
    save_cube("results/result_hsi.tiff", cube)
    Image.fromarray(synthesize_rgb(cube), mode="RGB").save("results/result_rgb.png")
    print(cube.shape, cube.wavelengths)
