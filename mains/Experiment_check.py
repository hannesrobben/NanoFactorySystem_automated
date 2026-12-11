import numpy as np, matplotlib.pyplot as plt
from nanofactorysystem.storage.experiment_file import ExperimentFile
from lab_checks.dhm_live import analyse

exp = ExperimentFile(r"C:\Users\Nanofactory\Documents\Femtika_Experiment\Hannes\Hollow_Rect\Hollow_Rect-A_20261210-1427\experiment.h5")
caps = exp.captures(kind="dhm")
for c in caps[-10:]:                      # die letzten 10 DHM-Aufnahmen
    print(c.capture_id, c.structure, c.phase, c.layer_id, c.offset_um, c.image_count)

rec, holos, params = exp.capture(caps[-1].capture_id)   # oder eine bestimmte ID: exp.capture("0012")
holo = holos[0]                            # erstes Einzelbild der Serie
print(analyse(holo, dc_radius=30))         # overflow, mean, max, modulation
print(params)                              # Geräteparameter dieser Aufnahme (u. a. Motorposition)

spec = np.log1p(np.abs(np.fft.fftshift(np.fft.fft2(holo.astype(float)))))
fig, ax = plt.subplots(1, 2, figsize=(12, 6))
ax[0].imshow(holo, cmap="gray"); ax[0].set_title(f"Hologramm {rec.capture_id}")
ax[1].imshow(spec, cmap="magma"); ax[1].set_title("Spektrum (log)")
plt.show()