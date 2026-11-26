"""ThoraxLens · versión Streamlit (gratis en Streamlit Community Cloud).

Misma red que la app Next.js: YOLO-cls nano + Grad-CAM sobre cortes de TC de tórax (IQ-OTH/NCCD).
Uso educativo: NO es un dispositivo médico ni entrega diagnósticos.
Ejecutar local:  streamlit run streamlit_app.py
"""

import base64
import hmac
import io
import json
import re
from pathlib import Path

import numpy as np
import pandas as pd
import streamlit as st
from matplotlib import colormaps
from PIL import Image

RAIZ = Path(__file__).parent
MODELO = RAIZ / "modelo"
INFO = json.loads((MODELO / "clases.json").read_text(encoding="utf-8"))
METRICAS = json.loads((MODELO / "metricas.json").read_text(encoding="utf-8"))
CLASES = [c["id"] for c in INFO["clases"]]
NOMBRE = {c["id"]: c["nombre"] for c in INFO["clases"]}
COLOR = {c["id"]: c["color"] for c in INFO["clases"]}
DESC = {c["id"]: c["descripcion"] for c in INFO["clases"]}
UMBRAL = METRICAS["umbral"]

st.set_page_config(page_title="ThoraxLens", page_icon="🫁", layout="wide")


@st.cache_resource(show_spinner="Cargando modelo…")
def cargar_red():
    import torch
    from torchvision import transforms
    from ultralytics import YOLO

    red = YOLO(MODELO / "yolo_cls.pt").model.float().eval()
    assert list(red.names.values()) == CLASES, "El orden de clases no coincide con clases.json"
    recorte = transforms.Compose([transforms.Resize(224), transforms.CenterCrop(224)])
    return red, recorte, transforms.ToTensor(), torch


def clasificar(img: Image.Image):
    """(probabilidades, Grad-CAM 7x7 normalizado, imagen recortada que vio la red)."""
    red, recorte, a_tensor, torch = cargar_red()
    base = recorte(img)
    x = a_tensor(base).unsqueeze(0).requires_grad_()
    with torch.enable_grad():
        for capa in red.model[:-1]:
            x = capa(x)
        cabeza = red.model[-1]
        act = cabeza.conv(x)
        act.retain_grad()
        logits = cabeza.linear(cabeza.pool(act).flatten(1))
        probs = logits.softmax(1)[0]
        logits[0, probs.argmax()].backward()
        pesos = act.grad.mean(dim=(2, 3), keepdim=True)
        cam = torch.relu((pesos * act).sum(1))[0]
        cam = cam / (cam.max() + 1e-8)
    return probs.detach().numpy(), cam.detach().numpy(), base


def superponer(base: Image.Image, cam: np.ndarray) -> Image.Image:
    base = base.resize((320, 320))
    calor = Image.fromarray(np.uint8(cam * 255)).resize(base.size, Image.BILINEAR)
    color = colormaps["jet"](np.asarray(calor) / 255.0)[..., :3]
    return Image.fromarray(np.uint8(0.55 * np.asarray(base) + 0.45 * color * 255))


def recomendacion_ia(clase: str, confianza: float, probs: dict) -> str:
    import anthropic

    ranking = ", ".join(f"{NOMBRE[c]} {p:.0%}" for c, p in sorted(probs.items(), key=lambda kv: -kv[1]))
    sistema = (
        "Eres ThoraxLens, asistente EDUCATIVO que explica resultados de un clasificador de tomografías de tórax "
        "(normal, benigno, maligno) en español de Chile. NO eres médico ni das diagnósticos; dilo al inicio. "
        "Sin tratamientos, fármacos ni pronósticos; solo próximos pasos generales (broncopulmonar/oncología, "
        "llevar imágenes e informe del radiólogo). Si la confianza está bajo el umbral, pide revisión humana. "
        "Máximo 180 palabras, markdown con 3 secciones: **Qué significa**, **Qué tan confiable es**, **Próximos pasos**."
    )
    msg = (f"Resultado: {NOMBRE[clase]} con confianza {confianza:.0%}. Probabilidades: {ranking}. "
           f"Umbral {UMBRAL:.0%} ({'BAJO el umbral' if confianza < UMBRAL else 'sobre el umbral'}).")
    r = anthropic.Anthropic(api_key=st.secrets["ANTHROPIC_API_KEY"]).messages.create(
        model=st.secrets.get("LLM_MODEL", "claude-haiku-5-5"), max_tokens=800, system=sistema,
        messages=[{"role": "user", "content": msg}],
    )
    return r.content[0].text


def hay_ia() -> bool:
    try:
        return "ANTHROPIC_API_KEY" in st.secrets
    except Exception:  # sin secrets.toml (p. ej. ejecución local): la IA generativa queda desactivada
        return False


def normalizar(c: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", c.upper())


# ---------------------------------------------------------------------------
st.title("🫁 ThoraxLens")
st.caption("Clasificador educativo de tomografías (TC) de tórax: normal · benigno · maligno. "
           "**No es un diagnóstico médico.**")

tab_analizar, tab_modelo = st.tabs(["Analizar", "Modelo y métricas"])

with tab_analizar:
    izq, der = st.columns([1, 1.4])
    with izq:
        ejemplos = {NOMBRE[c]: RAIZ / "ejemplos" / f"{c}.jpg" for c in CLASES if (RAIZ / "ejemplos" / f"{c}.jpg").exists()}
        archivo = st.file_uploader("Sube un corte de TC de tórax (JPG/PNG)", type=["jpg", "jpeg", "png"])
        ej = st.selectbox("…o prueba un ejemplo", ["—"] + list(ejemplos))
        img = None
        if archivo:
            img = Image.open(archivo).convert("RGB")
        elif ej != "—":
            img = Image.open(ejemplos[ej]).convert("RGB")
        if img:
            st.image(img, caption="Imagen original", use_container_width=True)

    with der:
        if img is None:
            st.info("Sube una imagen o elige un ejemplo para ver la predicción y el mapa Grad-CAM.")
        else:
            probs, cam, base = clasificar(img)
            i = int(probs.argmax())
            clase, conf = CLASES[i], float(probs[i])
            st.markdown(f"### Resultado: <span style='color:{COLOR[clase]}'>{NOMBRE[clase]}</span> · {conf:.1%}",
                        unsafe_allow_html=True)
            if conf < UMBRAL:
                st.warning(f"Confianza bajo el umbral calibrado ({UMBRAL:.0%}): requiere revisión humana.")
            st.write(DESC[clase])
            st.image(superponer(base, cam), caption="Grad-CAM: zonas que más pesaron en la decisión", width=320)
            st.bar_chart(pd.Series({NOMBRE[c]: float(p) for c, p in zip(CLASES, probs)}))

            if hay_ia():
                with st.expander("Recomendación con IA generativa (requiere clave de acceso)"):
                    clave = st.text_input("Clave de acceso", type="password")
                    if st.button("Generar recomendación"):
                        esperada = normalizar(st.secrets.get("CLAVE_ACCESO", ""))
                        if esperada and hmac.compare_digest(normalizar(clave).encode(), esperada.encode()):
                            try:
                                st.markdown(recomendacion_ia(clase, conf, {c: float(p) for c, p in zip(CLASES, probs)}))
                            except Exception as e:
                                st.error(f"No se pudo generar la respuesta ({type(e).__name__}).")
                        else:
                            st.error("Clave incorrecta.")

with tab_modelo:
    m = METRICAS
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Exactitud", f"{m['accuracy']:.1%}")
    c2.metric("Exactitud balanceada", f"{m['balanced_accuracy']:.1%}")
    c3.metric("Sensibilidad maligno", f"{m['sensibilidad_maligno']:.0%}")
    c4.metric("Falsos negativos", m["falsos_negativos"])
    st.caption(f"Conjunto de prueba: {m['n_test']} imágenes. Sin identificador de paciente en el dataset, "
               "las métricas pueden ser optimistas; la clase benigna es minoritaria (~10%).")
    st.subheader("Matriz de confusión (filas = real, columnas = predicha)")
    st.dataframe(pd.DataFrame(m["matriz_confusion"], index=[f"Real: {NOMBRE[c]}" for c in CLASES],
                              columns=[f"Pred: {NOMBRE[c]}" for c in CLASES]), use_container_width=True)
    st.subheader("Comparación de modelos")
    comp = pd.DataFrame(m["comparacion"]).rename(columns={
        "modelo": "Modelo", "balanced_accuracy": "Exactitud balanceada", "accuracy": "Exactitud",
        "falsos_negativos": "Falsos negativos (malignos)", "tamano_mb": "Tamaño (MB)", "ms_por_imagen": "ms/imagen"})
    st.dataframe(comp, hide_index=True, use_container_width=True)

st.divider()
st.caption("Proyecto educativo basado en el dataset IQ-OTH/NCCD. Código: github.com/danilo-ds7/thoraxlens")
