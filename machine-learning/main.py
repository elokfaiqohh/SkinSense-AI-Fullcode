from fastapi import FastAPI, File, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse
import os
import logging
import traceback
from tensorflow.keras.models import load_model
from tensorflow.keras.applications.mobilenet_v2 import preprocess_input
from PIL import Image
import numpy as np
import pandas as pd
import pickle
import io

app = FastAPI(title="Skincare API")

# Setup logger untuk debug detail
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
log_file = os.path.join(BASE_DIR, "log_model.txt")

logger = logging.getLogger("skincare_api")
logger.setLevel(logging.DEBUG)
formatter = logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")

file_handler = logging.FileHandler(log_file, mode="a", encoding="utf-8")
file_handler.setLevel(logging.DEBUG)
file_handler.setFormatter(formatter)

console_handler = logging.StreamHandler()
console_handler.setLevel(logging.INFO)
console_handler.setFormatter(formatter)

logger.handlers = []
logger.addHandler(file_handler)
logger.addHandler(console_handler)

logger.debug("Logger disiapkan untuk menulis ke %s", log_file)

# CORS agar bisa diakses Frontend
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],  # Ganti domain FE saat production
    allow_methods=["*"],
    allow_headers=["*"],
)

# =====================
# Load semua model
# =====================
try:
    logger.debug("Mulai memuat model dan file pendukung")
    model_gambar = load_model("models/model_terbaik.keras")
    logger.debug("model_gambar dimuat dari models/model_terbaik.keras")

    with open("models/class_names.pkl", "rb") as f:
        class_names = pickle.load(f)
    logger.debug("class_names dimuat dari models/class_names.pkl")

    model_rekomendasi = load_model("models/model_rekomendasi.keras")
    logger.debug("model_rekomendasi dimuat dari models/model_rekomendasi.keras")

    with open("models/encoders_rekomendasi.pkl", "rb") as f:
        encoders = pickle.load(f)
    logger.debug("encoders dimuat dari models/encoders_rekomendasi.pkl")

    kulit_enc = encoders['kulit_enc']
    bahan_enc = encoders['bahan_enc']

    df_rekomendasi = pd.read_csv("models/df_rekomendasi.csv")
    logger.debug("df_rekomendasi dimuat dari models/df_rekomendasi.csv dengan %s baris", len(df_rekomendasi))

    logger.info("✅ Semua model berhasil diload!")
except Exception as error:
    logger.exception("Gagal memuat file model atau data awal")
    raise RuntimeError(
        "Gagal memuat model atau file pendukung. Periksa apakah semua file model dan pickle tersedia dan dapat dibaca."
    ) from error


# =====================
# Endpoint 1: Prediksi Gambar
# =====================
@app.post("/predict-kulit")
async def predict_kulit(file: UploadFile = File(...)):
    logger.debug("Menerima request /predict-kulit")
    try:
        contents = await file.read()
        logger.debug("Baca file gambar dengan ukuran byte: %s", len(contents))

        img = Image.open(io.BytesIO(contents)).convert("RGB")
        img = img.resize((224, 224))
        img_array = np.array(img)
        img_array = preprocess_input(img_array)
        img_array = np.expand_dims(img_array, axis=0)
        logger.debug("Gambar diproses menjadi array dengan shape %s", img_array.shape)

        pred = model_gambar.predict(img_array)
        class_idx = np.argmax(pred)
        jenis_kulit = class_names[class_idx]
        confidence = float(np.max(pred))
        logger.info("Prediksi kulit: %s (confidence=%s)", jenis_kulit, confidence)

        return {
            "skin_type": jenis_kulit.capitalize(),
            "confidence": round(confidence, 3),
            "probabilities": {
                class_names[i].capitalize(): round(float(pred[0][i]), 3)
                for i in range(len(class_names))
            }
        }
    except Exception as error:
        logger.exception("Error saat memproses /predict-kulit")
        return {
            "error": "Gagal memproses prediksi kulit.",
            "detail": str(error),
            "traceback": traceback.format_exc()
        }


# =====================
# Endpoint 2: Rekomendasi Skincare
# =====================
@app.post("/rekomendasi")
async def rekomendasi(jenis_kulit: str, top_n: int = 5):
    logger.debug("Menerima request /rekomendasi dengan jenis_kulit=%s top_n=%s", jenis_kulit, top_n)
    try:
        valid_kulit = list(kulit_enc.classes_)
        jenis_kulit_kapitalisasi = jenis_kulit.capitalize()
        if jenis_kulit_kapitalisasi not in valid_kulit:
            err_msg = f"Jenis kulit tidak valid. Pilih: {valid_kulit}"
            logger.warning(err_msg)
            return {
                "error": err_msg,
                "detail": "Gunakan nilai jenis_kulit yang valid sesuai kelas model."
            }

        kulit_encoded = kulit_enc.transform([jenis_kulit_kapitalisasi])[0]
        input_data = np.array([[kulit_encoded]])
        logger.debug("Input untuk rekomendasi dibuat: %s", input_data.tolist())

        pred = model_rekomendasi.predict(input_data, verbose=0)[0]
        logger.debug("Prediksi rekomendasi output: %s", pred.tolist())

        top_n = min(top_n, len(pred))
        top_indices = pred.argsort()[-top_n:][::-1]
        top_bahan = bahan_enc.inverse_transform(top_indices)
        logger.info("Top bahan rekomendasi untuk %s: %s", jenis_kulit_kapitalisasi, top_bahan.tolist())

        hasil = (
            df_rekomendasi[df_rekomendasi['Bahan_Aktif'].isin(top_bahan)]
            [['Bahan_Aktif', 'Kategori_Fungsi']]
            .drop_duplicates(subset='Bahan_Aktif')
            .reset_index(drop=True)
        )

        rekomendasi_list = [
            {
                "Bahan_Standar": row["Bahan_Aktif"].lower(),
                "Kategori_Fungsi": row["Kategori_Fungsi"]
            }
            for _, row in hasil.iterrows()
        ]

        return {
            "skin_type": jenis_kulit_kapitalisasi,
            "recommendations": rekomendasi_list
        }
    except Exception as error:
        logger.exception("Error saat memproses /rekomendasi")
        return {
            "error": "Gagal memproses rekomendasi.",
            "detail": str(error),
            "traceback": traceback.format_exc()
        }


# =====================
# Endpoint 3: Predict + Rekomendasi Sekaligus
# =====================
@app.post("/analyze")
async def analyze(file: UploadFile = File(...), top_n: int = 5):
    logger.debug("Menerima request /analyze dengan top_n=%s", top_n)
    try:
        contents = await file.read()
        logger.debug("Baca file gambar dengan ukuran byte: %s", len(contents))

        img = Image.open(io.BytesIO(contents)).convert("RGB")
        img = img.resize((224, 224))
        img_array = preprocess_input(np.array(img))
        img_array = np.expand_dims(img_array, axis=0)
        logger.debug("Gambar diproses menjadi array dengan shape %s", img_array.shape)

        pred_gambar = model_gambar.predict(img_array)
        class_idx = np.argmax(pred_gambar)
        jenis_kulit = class_names[class_idx]
        confidence = float(np.max(pred_gambar))
        logger.info("Prediksi gambar analyze: %s (confidence=%s)", jenis_kulit, confidence)

        jenis_kulit_kapitalisasi = jenis_kulit.capitalize()
        kulit_encoded = kulit_enc.transform([jenis_kulit_kapitalisasi])[0]
        pred_rekomendasi = model_rekomendasi.predict(
            np.array([[kulit_encoded]]), verbose=0
        )[0]
        logger.debug("Prediksi rekomendasi berdasarkan hasil detect: %s", pred_rekomendasi.tolist())

        top_indices = pred_rekomendasi.argsort()[-top_n:][::-1]
        top_bahan = bahan_enc.inverse_transform(top_indices)
        logger.info("Top bahan rekomendasi analyze: %s", top_bahan.tolist())

        hasil = (
            df_rekomendasi[df_rekomendasi['Bahan_Aktif'].isin(top_bahan)]
            [['Bahan_Aktif', 'Kategori_Fungsi']]
            .drop_duplicates(subset='Bahan_Aktif')
            .reset_index(drop=True)
        )

        rekomendasi_list = [
            {
                "Bahan_Standar": row["Bahan_Aktif"].lower(),
                "Kategori_Fungsi": row["Kategori_Fungsi"]
            }
            for _, row in hasil.iterrows()
        ]

        probabilities = {
            class_names[i].capitalize(): round(float(pred_gambar[0][i]), 3)
            for i in range(len(class_names))
        }

        return {
            "skin_type": jenis_kulit_kapitalisasi,
            "confidence": round(confidence, 3),
            "probabilities": probabilities,
            "recommendations": rekomendasi_list
        }
    except Exception as error:
        logger.exception("Error saat memproses /analyze")
        return {
            "error": "Gagal memproses analyze.",
            "detail": str(error),
            "traceback": traceback.format_exc()
        }


# =====================
# Health Check & Frontend Dashboard
# =====================
@app.get("/", response_class=HTMLResponse)
def root():
    logger.debug("Menerima request / untuk root frontend")
    html_path = "index.html"
    if os.path.exists(html_path):
        with open(html_path, "r", encoding="utf-8") as f:
            return HTMLResponse(content=f.read(), status_code=200)
    logger.warning("Frontend index.html tidak ditemukan: %s", html_path)
    return HTMLResponse(content="<h1>Frontend index.html tidak ditemukan!</h1>", status_code=404)


@app.get("/health")
def health():
    logger.debug("Menerima request /health")
    return {"status": "API Skincare berjalan ✅"}