# utu_biosignal — candidate HARD constraints extracted from the LLM-compiled memory

Source: agents/simulator/workspace/memory/utu_biosignal/MEMORY.compiled.md (LLM-generated, NO citations).
Selection rule: bullets under Field:/Coupling: sections that contain a number and a hard word
(must / cannot / impossible / incompatible / never / invalid). These are NOT verified — every row
needs a human decision (keep as HARD with a source, downgrade to SOFT, or drop) before it goes into
agents/simulator/memory/constraints/utu_biosignal.md. This file is NOT read by the pipeline.

16 candidate bullets from 7 sections.

| # | section | rule (verbatim) | decision |
|---|---|---|---|
| 1 | Field: bi_mu | Bradycardia/sleep tier: clean noise, ecg_noise_amplitude ≤ 0.05 (consistent across sources; one source allows up to 0.1 for general resting/sleep); noise source ecg_noise_name ∈ ['model','baseline_wander']; high alpha (pink noise) 0.7–1.0 in some sources; avoid ecg_noise_alpha < 0.3 (white noise inc | |
| 2 | Field: bi_mu | Noise source ranges by name: 'model' pairs with bi_mu ∈ [0.8, 1.2] s (one source: [0.8, 1.5] s; another: more broadly [0.6, 1.2] s); 'hand_movement' pairs with bi_mu ∈ [0.7, 1.0] s, incompatible with sleep (bi_mu > 1.1 s); 'walking' pairs with bi_mu ∈ [0.4, 0.7] s (one source: [0.4, 0.8] s), incompa | |
| 3 | Field: bi_mu | If artifact type is 'ma' (muscle artifact): incompatible with sleep/stationary rest — bi_mu > 1.1 s is excluded; realistic range bi_mu ∈ [0.4, 0.7]–[0.4, 0.9] s (activity-related); other sources state 'ma' couples to bi_mu ∈ [0.4, 0.7]–[0.5, 0.8] s (exercise HR) or elevated bi_mu 0.4–0.9 s. | |
| 4 | Field: ecg_noise_name | If the scenario involves sleep (bi_mu > 1.0 s), then 'walking' is incompatible / must not be selected. | |
| 5 | Field: ecg_noise_name | If the scenario involves sleep (bi_mu > 1.1 s), then 'hand_movement' is incompatible / must not be selected. | |
| 6 | Field: ppg_noise_name | If the scenario involves sleep, ppg_noise_name='walking' is incompatible (requires bi_mu > 1.0 s, i.e. sleep-range HR). | |
| 7 | Coupling: hand_movement | Avoid pairing 'hand_movement' with bi_mu < 0.6 s (incompatible with heavy exercise). | |
| 8 | Coupling: hand_movement | Avoid pairing with bi_bc > 0.08 s (sleep-like respiratory modulation incompatible with finger motion). | |
| 9 | Coupling: hand_movement | If the scenario involves sleep, do not pair hand_movement with bi_mu > 1.1 s (a sleeping subject cannot move hands). | |
| 10 | Coupling: hand_movement | If the scenario involves sleep, do not pair hand_movement with bi_bc > 0.08 s (sleep-like respiratory modulation incompatible with finger motion). | |
| 11 | Coupling: ma | Incompatible with sleep: bi_mu > 1.1 s (per one source) or bi_mu > 1.0 s (per another source). | |
| 12 | Coupling: muscle_artifact | Muscle artifact is incompatible with sleep or stationary resting: avoid pairing with bi_mu > 1.0 s (one source) or bi_mu > 1.1 s (other sources). | |
| 13 | Coupling: walking | Avoid pairing 'walking' with bi_mu > 1.0 s (resting/sleep-like HR incompatible with ambulatory activity); one source states the incompatibility threshold as bi_mu > 0.8 s (bradycardia HR ranges, physiologically implausible); do NOT pair with resting HR bi_mu ∈ [0.8, 1.0] s. | |
| 14 | Coupling: walking | Walking is incompatible with sleep-like or stationary/resting parameters: avoid pairing with low bi_bc (specific low-bi_bc thresholds mentioned: < 0.05 s in one source, < 0.03 s in another — both kept as given); one source instead recommends bi_bc ∈ [0.01, 0.05] s (reduced parasympathetic tone) when | |
| 15 | Coupling: walking | If the scenario involves sleep (e.g., subject sleeping in a laboratory setting, or bi_mu > 1.1 s sleep bradycardia), walking noise source must NOT be selected for ecg_noise_name or ppg_noise_name, since walking implies an ambulatory, non-sleeping subject; use 'model' or 'baseline_wander' instead. Th | |
| 16 | Coupling: walking | If the scenario is described as "mild motion artifact", walking noise source is NOT appropriate; use 'model', 'hand_movement', or a low-amplitude 'muscle_artifact' instead. If walking must be used in such a mild scenario, keep noise amplitude very low (< 0.03 normalized_std) to simulate a "mild" art | |