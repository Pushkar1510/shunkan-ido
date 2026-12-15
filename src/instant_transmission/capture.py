from __future__ import annotations

import logging
import sys

import cv2
import numpy as np

_log = logging.getLogger(__name__)

# A single missed grab is common while a camera warms up. Raise only after
# several failures in one read so a transient miss does not kill the loop.
_MAX_READ_ATTEMPTS = 5


class CameraCapture:
    def __init__(self, camera: int, width: int, height: int, fps: int) -> None:
        self._camera = camera
        if sys.platform.startswith("linux"):
            self._cap = cv2.VideoCapture(camera, cv2.CAP_V4L2)
        else:
            self._cap = cv2.VideoCapture(camera)
        if not self._cap.isOpened():
            self._cap.release()
            raise RuntimeError(f"Could not open camera {camera}")
        # Ask for MJPG before the size. Many webcams only reach 30 fps at
        # 720p compressed; the raw YUYV default is often capped at 10 fps.
        self._cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
        self._cap.set(cv2.CAP_PROP_FRAME_WIDTH, width)
        self._cap.set(cv2.CAP_PROP_FRAME_HEIGHT, height)
        self._cap.set(cv2.CAP_PROP_FPS, fps)
        # Keep only the newest frame so a slow loop does not show old ones.
        self._cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
        fourcc = int(self._cap.get(cv2.CAP_PROP_FOURCC))
        _log.info(
            "Camera %s: %dx%d @ %.0f fps (%s)",
            camera,
            int(self._cap.get(cv2.CAP_PROP_FRAME_WIDTH)),
            int(self._cap.get(cv2.CAP_PROP_FRAME_HEIGHT)),
            self._cap.get(cv2.CAP_PROP_FPS),
            "".join(chr((fourcc >> (8 * i)) & 0xFF) for i in range(4)) or "?",
        )

    def read(self) -> np.ndarray:
        for _ in range(_MAX_READ_ATTEMPTS):
            if not self._cap.isOpened():
                break
            ok, frame = self._cap.read()
            if ok and frame is not None and frame.size > 0:
                return frame
        raise RuntimeError(f"Camera {self._camera} grab failed repeatedly")

    def close(self) -> None:
        self._cap.release()
