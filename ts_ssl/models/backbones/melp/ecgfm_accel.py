from ts_ssl.models.backbones.melp.ecgfm_model import ECGFMModel


class ECGFMAccel(ECGFMModel):
    """ECG-FM variant configured for 3-channel accelerometer signals."""

    def __init__(self, *args, **kwargs):
        kwargs.setdefault("num_leads", 3)
        super().__init__(*args, **kwargs)


# Backwards compatible alias
ECGFM_Accel = ECGFMAccel
