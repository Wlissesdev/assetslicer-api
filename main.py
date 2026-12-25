import asyncio
import cv2
import numpy as np
import io
import os
import re
import time
import zipfile
from fastapi import FastAPI, File, UploadFile, Form, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse

MAX_UPLOAD_BYTES = 10 * 1024 * 1024
MAX_IMAGE_WIDTH = 8192
MAX_IMAGE_HEIGHT = 8192
MAX_IMAGE_PIXELS = 16_000_000
MAX_GRID_CELLS = 256
MAX_ZIP_BYTES = 50 * 1024 * 1024
PROCESSING_SEMAPHORE = asyncio.Semaphore(2)
RATE_LIMIT_WINDOW_SECONDS = 60
RATE_LIMIT_REQUESTS = 12
RATE_LIMIT_BUCKETS = {}

app = FastAPI(title="AssetSlicer API")

allowed_origins = [
    origin.strip()
    for origin in os.getenv("ASSETSLICER_ALLOWED_ORIGINS", "http://127.0.0.1:8000,http://localhost:8000").split(",")
    if origin.strip()
]
app.add_middleware(
    CORSMiddleware,
    allow_origins=allowed_origins,
    allow_methods=["GET", "POST"],
    allow_headers=["Content-Type"],
    allow_credentials=False,
)

@app.middleware("http")
async def protect_resource_usage(request: Request, call_next):
    if request.url.path == "/health":
        return await call_next(request)
    try:
        content_length = int(request.headers.get("content-length", "0"))
    except ValueError:
        return JSONResponse({"detail": "Content-Length inválido."}, status_code=400)
    if content_length > MAX_UPLOAD_BYTES + 128 * 1024:
        return JSONResponse({"detail": "Solicitação excede o limite de tamanho."}, status_code=413)

    client_ip = request.client.host if request.client else "unknown"
    now = int(time.time())
    window = now // RATE_LIMIT_WINDOW_SECONDS
    count, previous_window = RATE_LIMIT_BUCKETS.get(client_ip, (0, window))
    if previous_window != window:
        count = 0
    count += 1
    RATE_LIMIT_BUCKETS[client_ip] = (count, window)
    if count > RATE_LIMIT_REQUESTS:
        retry_after = RATE_LIMIT_WINDOW_SECONDS - (now % RATE_LIMIT_WINDOW_SECONDS)
        return JSONResponse(
            {"detail": "Limite de solicitações excedido."},
            status_code=429,
            headers={"Retry-After": str(retry_after)},
        )
    if len(RATE_LIMIT_BUCKETS) > 5000:
        for key, (_, bucket_window) in list(RATE_LIMIT_BUCKETS.items()):
            if bucket_window < window - 1:
                RATE_LIMIT_BUCKETS.pop(key, None)

    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Cache-Control"] = "no-store"
    return response

def inspect_image_header(data: bytes):
    if len(data) >= 24 and data[:8] == bytes([137, 80, 78, 71, 13, 10, 26, 10]) and data[12:16] == b"IHDR":
        width = int.from_bytes(data[16:20], "big")
        height = int.from_bytes(data[20:24], "big")
        return "image/png", width, height
    if len(data) >= 4 and data[:2] == bytes([255, 216]):
        offset = 2
        sof_markers = {192, 193, 194, 195, 197, 198, 199, 201, 202, 203, 205, 206, 207}
        while offset + 4 <= len(data):
            if data[offset] != 255:
                offset += 1
                continue
            while offset < len(data) and data[offset] == 255:
                offset += 1
            if offset >= len(data):
                break
            marker = data[offset]
            offset += 1
            if marker in {216, 217, 1} or 208 <= marker <= 215:
                continue
            if offset + 2 > len(data):
                break
            segment_length = int.from_bytes(data[offset:offset + 2], "big")
            if segment_length < 2 or offset + segment_length > len(data):
                break
            if marker in sof_markers and segment_length >= 7:
                height = int.from_bytes(data[offset + 3:offset + 5], "big")
                width = int.from_bytes(data[offset + 5:offset + 7], "big")
                return "image/jpeg", width, height
            offset += segment_length
    raise HTTPException(status_code=415, detail="Envie uma imagem PNG ou JPEG válida.")

def validate_image_dimensions(width: int, height: int):
    if (
        width < 1 or height < 1
        or width > MAX_IMAGE_WIDTH
        or height > MAX_IMAGE_HEIGHT
        or width * height > MAX_IMAGE_PIXELS
    ):
        raise HTTPException(status_code=413, detail="Imagem excede os limites de dimensões ou pixels.")

def safe_prefix(value: str) -> str:
    prefix = re.sub(r"[^a-zA-Z0-9_-]+", "_", str(value or "asset")).strip("_")[:40]
    return prefix or "asset"


def extrair_assets_em_memoria(
    img_bytes: bytes,
    grid_rows: int,
    grid_cols: int,
    bg_r: int = 255,
    bg_g: int = 255,
    bg_b: int = 255,
    tolerancia: int = 15,
    erosao_iteracoes: int = 1,
    padding_seguranca: int = 50,
    padding_final: int = 10,
    prefix: str = "asset",
) -> dict[str, bytes]:
    """
    Lógica exata do ssesf.py, adaptada para rodar em memória (sem disco).
    Retorna um dict { nome_arquivo: bytes_png }.
    """
    if not isinstance(img_bytes, bytes) or not img_bytes or len(img_bytes) > MAX_UPLOAD_BYTES:
        raise ValueError("Imagem vazia ou acima do limite de 10 MB.")
    if not (1 <= grid_rows <= 32 and 1 <= grid_cols <= 32 and grid_rows * grid_cols <= MAX_GRID_CELLS):
        raise ValueError("A grade deve ter de 1 a 32 linhas/colunas e no máximo 256 células.")
    _, header_width, header_height = inspect_image_header(img_bytes)
    validate_image_dimensions(header_width, header_height)

    nparr = np.frombuffer(img_bytes, np.uint8)
    img = cv2.imdecode(nparr, cv2.IMREAD_UNCHANGED)
    if img is None:
        raise ValueError("Não foi possível decodificar a imagem.")

    if len(img.shape) == 2:
        img = cv2.cvtColor(img, cv2.COLOR_GRAY2BGRA)
    elif len(img.shape) == 3 and img.shape[2] == 3:
        img = cv2.cvtColor(img, cv2.COLOR_BGR2BGRA)
    elif len(img.shape) != 3 or img.shape[2] != 4:
        raise ValueError("A imagem precisa ter 1, 3 ou 4 canais.")

    height, width = img.shape[:2]
    validate_image_dimensions(width, height)
    if grid_rows > height or grid_cols > width:
        raise ValueError("A grade é maior que as dimensões da imagem.")
    if not (0 <= tolerancia <= 442 and 0 <= erosao_iteracoes <= 5):
        raise ValueError("Tolerância ou erosão fora do limite permitido.")
    if not (0 <= padding_seguranca <= 250 and 0 <= padding_final <= 100):
        raise ValueError("Padding fora do limite permitido.")
    cell_width = width // grid_cols
    cell_height = height // grid_rows

    resultados = {}

    for row in range(grid_rows):
        for col in range(grid_cols):
            x1 = max(0, col * cell_width - padding_seguranca)
            y1 = max(0, row * cell_height - padding_seguranca)
            x2 = min(width, (col + 1) * cell_width + padding_seguranca)
            y2 = min(height, (row + 1) * cell_height + padding_seguranca)

            roi = img[y1:y2, x1:x2].copy()

            b, g, r, a = cv2.split(roi)

            # Máscara: pixels que NÃO são o fundo (dentro da tolerância cor configurável)
            dist = np.sqrt(
                (r.astype(np.int32) - bg_r) ** 2 +
                (g.astype(np.int32) - bg_g) ** 2 +
                (b.astype(np.int32) - bg_b) ** 2
            ).astype(np.float32)

            mask_inicial = np.where(dist < tolerancia, 0, 255).astype(np.uint8)

            # Encontra os contornos
            contours, _ = cv2.findContours(
                mask_inicial, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE
            )

            if not contours:
                # Célula vazia — pula
                continue

            # Pega o maior contorno (o personagem/sprite)
            maior_contorno = max(contours, key=cv2.contourArea)

            # Cria silhueta base (molde duro)
            mascara_base = np.zeros_like(mask_inicial)
            cv2.drawContours(
                mascara_base, [maior_contorno], -1, 255, thickness=cv2.FILLED
            )

            # --- FILTRO ANTI-SERRILHADO (idêntico ao ssesf.py) ---

            # 1. Erosão: remove franja do fundo nas bordas
            kernel = np.ones((3, 3), np.uint8)
            mascara_encolhida = cv2.erode(
                mascara_base, kernel, iterations=erosao_iteracoes
            )

            # 2. Gaussian Blur: suaviza a borda para transição natural
            mascara_suave = cv2.GaussianBlur(mascara_encolhida, (3, 3), 0)

            # 3. Monta imagem final com máscara suave como canal Alpha
            roi_limpo = cv2.merge((b, g, r, mascara_suave))

            # --- FIM DO FILTRO ---

            # Enquadramento justo ao redor do sprite
            x, y, w, h = cv2.boundingRect(maior_contorno)

            fx1 = max(0, x - padding_final)
            fy1 = max(0, y - padding_final)
            fx2 = min(roi.shape[1], x + w + padding_final)
            fy2 = min(roi.shape[0], y + h + padding_final)

            asset_final = roi_limpo[fy1:fy2, fx1:fx2]

            # Codifica PNG em memória
            success, encoded = cv2.imencode(".png", asset_final)
            if success:
                nome = f"{prefix}_{row}_{col}.png"
                resultados[nome] = encoded.tobytes()

    return resultados


@app.post("/process")
async def process_image(
    file: UploadFile = File(...),
    rows: int = Form(3),
    cols: int = Form(3),
    bg_r: int = Form(255),
    bg_g: int = Form(255),
    bg_b: int = Form(255),
    tolerancia: int = Form(15),
    erosao: int = Form(1),
    padding_seguranca: int = Form(50),
    padding_final: int = Form(10),
    prefix: str = Form("asset"),
):
    if file.content_type not in {"image/png", "image/jpeg"}:
        raise HTTPException(status_code=415, detail="Envie PNG ou JPEG.")
    img_bytes = await file.read(MAX_UPLOAD_BYTES + 1)
    await file.close()
    if not img_bytes or len(img_bytes) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="Imagem vazia ou acima do limite de 10 MB.")

    detected_type, width, height = inspect_image_header(img_bytes)
    validate_image_dimensions(width, height)
    if detected_type != file.content_type:
        raise HTTPException(status_code=415, detail="O conteúdo não corresponde ao tipo informado.")

    safe_name = safe_prefix(prefix)
    async with PROCESSING_SEMAPHORE:
        try:
            assets = await asyncio.to_thread(
                extrair_assets_em_memoria,
                img_bytes=img_bytes,
                grid_rows=rows,
                grid_cols=cols,
                bg_r=bg_r,
                bg_g=bg_g,
                bg_b=bg_b,
                tolerancia=tolerancia,
                erosao_iteracoes=erosao,
                padding_seguranca=padding_seguranca,
                padding_final=padding_final,
                prefix=safe_name,
            )
        except HTTPException:
            raise
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error))
        except Exception:
            raise HTTPException(status_code=422, detail="Não foi possível processar a imagem.")

    if not assets:
        raise HTTPException(
            status_code=422,
            detail="Nenhum asset encontrado. Verifique as configurações de grade e cor de fundo.",
        )
    if sum(len(data) for data in assets.values()) > MAX_ZIP_BYTES:
        raise HTTPException(status_code=413, detail="Os recortes excedem o limite de saída.")

    zip_buffer = io.BytesIO()
    with zipfile.ZipFile(zip_buffer, "w", zipfile.ZIP_DEFLATED) as zf:
        for nome, data in assets.items():
            zf.writestr(nome, data)
    zip_buffer.seek(0)

    filename = f"{safe_name}_assets.zip"
    return StreamingResponse(
        zip_buffer,
        media_type="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "no-store",
        },
    )


@app.get("/health")
def health():
    return {"status": "ok", "engine": "OpenCV + ssesf.py logic"}
