import numpy as np
from timestral import TimestralForecaster

forecaster = TimestralForecaster.from_pretrained(
    "mistralai/Timestral-209M", device="cpu"
)

T, H = 168, 24  # 7 jours d'historique horaire -> horizon 24h
context = np.sin(np.linspace(0, 14 * np.pi, T))[None, None, :] + 50.0  # (B=1, V=1, T)

# Covariable connue uniquement sur le passé (ex: humidité / débit mesuré)
past_cov = np.random.normal(0.5, 0.1, size=(1, 1, T))

# Covariables connues passé + futur (ex: pluie prévue + indicateur week-end 0/1)
known_cov = np.zeros((1, 2, T + H), dtype=np.float32)
known_cov[0, 0, :] = np.maximum(0.0, np.sin(np.linspace(0, 8, T + H)))  # pluie mm/h
known_cov[0, 1, ::24] = 1.0  # flag binaire

# Covariable catégorielle connue (ex: régime tarifaire / mode vanne 0, 1, 2)
cat_known = np.zeros((1, 1, T + H), dtype=np.float32)
cat_known[0, 0, -H:] = 2.0

out = forecaster.forecast(
    context,
    prediction_length=H,
    past_covariates=past_cov,
    known_covariates=known_cov,
    categorical_known_covariates=cat_known,
    symmetric_averaging=False,  # 2x plus rapide, pas de symétrisation forcée
    clip_nonnegative=False,  # autorise les valeurs négatives si besoin
)

q10 = out.quantile(0.1)[0, 0].numpy()
q50 = out.median[0, 0].numpy()
q90 = out.quantile(0.9)[0, 0].numpy()

print(q10)
print(q50)
