# app.py
import streamlit as st
import pandas as pd
import geopandas as gpd
import plotly.express as px
import os
from datetime import datetime
import leafmap.foliumap as leafmap
import folium
from folium.plugins import MarkerCluster
from shapely.geometry import Point
from shapely.ops import transform
import html
import unicodedata
from streamlit.components.v1 import html as st_html

# =========================
# Config
# =========================
st.set_page_config(page_title="Panel México", layout="wide")

USUARIOS_VALIDOS = {"admin": "1234", "jalisco": "seguro2025", "invitado": "demo"}

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
# GeoJSON nacionales (según tu listado en C:\...\Farfay)
PATH_ENTIDAD = os.path.join(BASE_DIR, "nacional_entidad.geojson")
PATH_MUN     = os.path.join(BASE_DIR, "nacional_municipios.geojson")
PATH_DL      = os.path.join(BASE_DIR, "nacional_distritos_locales.geojson")
PATH_DF      = os.path.join(BASE_DIR, "nacional_distritos_federales.geojson")
PATH_SEC     = os.path.join(BASE_DIR, "nacional_secciones.geojson")
PATH_LOC     = os.path.join(BASE_DIR, "nacional_localidades.geojson")

def first_existing(*names):
    for nm in names:
        p = os.path.join(BASE_DIR, nm)
        if os.path.exists(p):
            return p
    # muestra algo útil si no encontró nada
    st.sidebar.error(f"No encontré ninguno de: {names} (revisa nombres/extensiones y la carpeta)")
    return os.path.join(BASE_DIR, names[0])

# Tu CSV/Excel de individuos
ARCHIVO_INDIVIDUOS = os.path.join(BASE_DIR, "dbo.jalisco1.xls")

# =========================
# Socioelectoral (nuevos paths)
# =========================
PATH_PRES2024 = first_existing(
    "PRES_2024.csv", "pres_2024.csv", "prep_presidencia_2024.csv",
    "PRES_2024.xlsx", "pres_2024.xlsx", "prep_presidencia_2024.xlsx"
)

# CONEVAL IRS 2020
PATH_IRS_MUN = first_existing("IRS_entidades_mpios_2020.xlsx","IRS_entidades_mpios_2020.xls")
PATH_IRS_LOC = first_existing("IRS_localidades_2020.xlsx","IRS_localidades_2020.xls")

# INEGI ITER 2020 (opcional; lo usamos sólo si hace falta pob/viv en agregaciones)
PATH_ITER_LOC = os.path.join(BASE_DIR, "conjunto_de_datos_iter_00CSV20.csv")

# =========================
# Login
# =========================
def login():
    st.sidebar.title("🔐 Inicio de sesión")
    if "autenticado" not in st.session_state:
        st.session_state.autenticado = False
    if not st.session_state.autenticado:
        u = st.sidebar.text_input("Usuario")
        p = st.sidebar.text_input("Contraseña", type="password")
        if st.sidebar.button("Ingresar"):
            if u in USUARIOS_VALIDOS and USUARIOS_VALIDOS[u] == p:
                st.session_state.autenticado = True
                st.success(f"Bienvenido, {u} 👋")
            else:
                st.sidebar.error("Credenciales incorrectas")
    return st.session_state.autenticado

# =========================
# Utilidades de texto
# =========================
def clean_text(s):
    if pd.isna(s):
        return ""
    try:
        s = unicodedata.normalize("NFKC", str(s))
        s = s.encode("utf-8", "ignore").decode("utf-8", "ignore")
        return s
    except Exception:
        try:
            return str(s).encode("utf-8", "ignore").decode("utf-8", "ignore")
        except Exception:
            return ""

import re
def _norm_name(s: str) -> str:
    if s is None:
        return ""
    s = str(s)
    # quita prefijos tipo "01 " o "001-" o "01."
    s = re.sub(r"^\s*\d+\s*[-.]?\s*", "", s)
    # quita acentos
    s = unicodedata.normalize("NFKD", s)
    s = "".join(ch for ch in s if not unicodedata.combining(ch))
    # to lower + colapsa espacios
    s = s.casefold()
    s = re.sub(r"\s+", " ", s).strip()
    return s

def safe_str(x):
    return html.escape(clean_text(x))

def sanitize_dataframe_text(df):
    obj_cols = df.select_dtypes(include=["object"]).columns.tolist()
    for c in obj_cols:
        df[c] = df[c].map(clean_text)
    if "x" in df.columns:
        df["x"] = pd.to_numeric(df["x"], errors="coerce")
    if "y" in df.columns:
        df["y"] = pd.to_numeric(df["y"], errors="coerce")
    return df

def pick_first_existing_column(gdf, candidates):
    for c in candidates:
        if c in gdf.columns:
            return c
    return None

def _make_valid(gdf):
    try:
        gdf = gdf.copy()
        def _fix(geom):
            if geom is None or geom.is_empty:
                return geom
            gt = getattr(geom, "geom_type", "")
            # repara SOLO líneas/polígonos; deja los puntos intactos
            if gt in ("Polygon", "MultiPolygon", "LineString", "MultiLineString"):
                try:
                    return geom.buffer(0)
                except Exception:
                    return geom
            return geom
        gdf["geometry"] = gdf.geometry.apply(_fix)
    except Exception:
        pass
    return gdf

def _swap_xy(geom):
    if geom is None or geom.is_empty:
        return geom
    return transform(lambda x, y, z=None: (y, x), geom)

def _maybe_swap_lonlat(gdf):
    """
    Si los límites no parecen lon/lat en grados, intenta un swap (x,y)->(y,x).
    (Versión segura que usa shapely.transform)
    """
    try:
        if gdf is None or gdf.empty or gdf.geometry.is_empty.all():
            return gdf
        minx, miny, maxx, maxy = gdf.total_bounds
        if (minx < -180) or (maxx > 180) or (miny < -90) or (maxy > 90):
            gdf = gdf.copy()
            gdf["geometry"] = gdf.geometry.apply(_swap_xy)
        return gdf
    except Exception:
        return gdf

# =========================
# Heurísticas de CRS (arreglo clave)
# =========================
MEX_BBOX = (-122.5, 12.0, -84.0, 34.0)  # lon/lat aprox de México

def _looks_like_lonlat(bounds):
    minx, miny, maxx, maxy = bounds
    return (-180 <= minx <= 180) and (-180 <= maxx <= 180) and (-90 <= miny <= 90) and (-90 <= maxy <= 90)

def _inside_mexico(bounds):
    minx, miny, maxx, maxy = bounds
    return (MEX_BBOX[0] <= minx <= MEX_BBOX[2]) and (MEX_BBOX[0] <= maxx <= MEX_BBOX[2]) and \
           (MEX_BBOX[1] <= miny <= MEX_BBOX[3]) and (MEX_BBOX[1] <= maxy <= MEX_BBOX[3])

def _fix_crs_smart(gdf, layer_name=""):
    """
    Repara capas mal declaradas como 4326 pero en metros (INEGI LCC/UTM).
    Estrategia:
      1) Si CRS==4326 y bounds parecen grados → retornar (con posible swap).
      2) Si no parecen grados, probamos candidatos (EPSG y PROJ strings) y
         escogemos el primero que, al re-proyectar a 4326, caiga dentro de México.
      3) Último recurso: swap directo y asumir 4326 si cae en México.
    """
    if gdf is None or gdf.empty:
        return gdf

    try:
        if gdf.crs and getattr(gdf.crs, "to_epsg", lambda: None)() == 4326:
            if _looks_like_lonlat(gdf.total_bounds):
                return _maybe_swap_lonlat(gdf)
    except Exception:
        pass

    # Candidatos EPSG más comunes
    epsg_candidates = [
        "EPSG:6372",  # Mexico ITRF2008 / LCC (INEGI) - puede no estar en todas las instalaciones
        "EPSG:6362",  # Mexico ITRF92 / LCC
        "EPSG:3857",  # Web Mercator (por si acaso)
        "EPSG:32611", "EPSG:32612", "EPSG:32613", "EPSG:32614", "EPSG:32615", "EPSG:32616",  # UTM 11–16N
    ]

    # Candidatos PROJ LCC (dos variantes: con y sin false easting 2,500,000)
    proj_candidates = [
        # INEGI LCC (parámetros típicos)
        "+proj=lcc +lat_1=17.5 +lat_2=29.5 +lat_0=12 +lon_0=-102 +x_0=2500000 +y_0=0 +datum=WGS84 +units=m +no_defs",
        "+proj=lcc +lat_1=17.5 +lat_2=29.5 +lat_0=12 +lon_0=-102 +x_0=0 +y_0=0 +datum=WGS84 +units=m +no_defs",
    ]

    # 2a) probar EPSG
    for epsg in epsg_candidates:
        try:
            g2 = gdf.copy()
            g2 = g2.set_crs(epsg, allow_override=True).to_crs(4326)
            if _looks_like_lonlat(g2.total_bounds) and _inside_mexico(g2.total_bounds):
                if layer_name:
                    st.sidebar.info(f"✅ {layer_name}: reinterpretado como {epsg} → WGS84")
                return _maybe_swap_lonlat(g2)
        except Exception:
            continue

    # 2b) probar PROJ strings
    for proj_str in proj_candidates:
        try:
            g2 = gdf.copy()
            g2 = g2.set_crs(proj_str, allow_override=True).to_crs(4326)
            if _looks_like_lonlat(g2.total_bounds) and _inside_mexico(g2.total_bounds):
                if layer_name:
                    st.sidebar.info("✅ {}: reinterpretado como LCC INEGI (PROJ) → WGS84".format(layer_name))
                return _maybe_swap_lonlat(g2)
        except Exception:
            continue

    # 3) Último recurso: swap y asumir 4326
    try:
        g2 = gdf.copy()
        g2["geometry"] = g2.geometry.apply(_swap_xy)
        if _looks_like_lonlat(g2.total_bounds) and _inside_mexico(g2.total_bounds):
            g2 = g2.set_crs(4326, allow_override=True)
            if layer_name:
                st.sidebar.warning(f"⚠️ {layer_name}: se asumió swap + 4326 por heurística")
            return g2
    except Exception:
        pass

    if layer_name:
        st.sidebar.error(f"❌ {layer_name}: no se pudo inferir CRS (seguirá como viene)")
    return gdf

# Depuración opcional de estructura de GeoJSON (muestra el archivo tal cual viene)
def debug_geojson_structure():
    st.sidebar.header("🔍 Depuración de GeoJSON (archivo original)")
    if st.sidebar.button("Verificar estructura de GeoJSON"):
        for name, path in [
            ("Entidades", PATH_ENTIDAD),
            ("Municipios", PATH_MUN),
            ("Distritos Locales", PATH_DL),
            ("Distritos Federales", PATH_DF),
            ("Secciones", PATH_SEC),
            ("Localidades", PATH_LOC)
        ]:
            if os.path.exists(path):
                try:
                    gdf = gpd.read_file(path)
                    st.sidebar.write(f"**{name}**:")
                    st.sidebar.write(f"- Columnas: {list(gdf.columns)}")
                    st.sidebar.write(f"- CRS declarado: {gdf.crs}")
                    if not gdf.empty:
                        minx, miny, maxx, maxy = gdf.total_bounds
                        st.sidebar.write(f"- Límites: X({minx:.2f} → {maxx:.2f}), Y({miny:.2f} → {maxy:.2f})")
                    st.sidebar.write("---")
                except Exception as e:
                    st.sidebar.error(f"Error con {name}: {e}")
            else:
                st.sidebar.warning(f"{name}: Archivo no encontrado")

# =========================
# Carga de capas (cache)
# =========================
@st.cache_data(show_spinner=False)
def load_gdf(path, only_types=None, layer_name=""):
    if not os.path.exists(path):
        st.warning(f"⚠️ No se encontró el archivo: {path}")
        return None
    try:
        ext = os.path.splitext(path)[1].lower()
        if ext == ".parquet":
            gdf = gpd.read_parquet(path)
        else:
            gdf = gpd.read_file(path)
        # Reparación CRS si es vector (en Parquet normalmente ya viene EPSG:4326)
        gdf = _fix_crs_smart(gdf, layer_name=layer_name)
        if only_types:
            gdf = gdf[gdf.geometry.geom_type.isin(only_types)]
        return _make_valid(gdf)
    except Exception as e:
        st.error(f"❌ Error al cargar {os.path.basename(path)}: {e}")
        return None

@st.cache_data(show_spinner=False)
def gdf_entidades():
    g = load_gdf(PATH_ENTIDAD, only_types=["Polygon", "MultiPolygon"], layer_name="Entidades")
    if g is None or g.empty:
        return g
    name_col = pick_first_existing_column(g, ["NOM_ENT", "NOMBRE", "ENTIDAD_NA", "NOM_ENTIDAD", "ESTADO", "NOM_EST"])
    code_col = pick_first_existing_column(g, ["ENTIDAD", "CVE_ENT", "CVEGEO", "CVE_ENTI", "CVE_ENT_"])
    if name_col is None:
        name_col = [c for c in g.columns if c != "geometry"][0]
    g = g.rename(columns={name_col: "NOMBRE_ESTADO"})
    if code_col:
        g = g.rename(columns={code_col: "CODIGO_ENT"})
    else:
        g["CODIGO_ENT"] = range(1, len(g) + 1)
    g["NOMBRE_ESTADO"] = g["NOMBRE_ESTADO"].map(clean_text)
    return g

@st.cache_data(show_spinner=False)
def lista_estados():
    ge = gdf_entidades()
    return [] if ge is None else sorted(ge["NOMBRE_ESTADO"].dropna().unique().tolist())

def _cod_estado(nombre_estado):
    ge = gdf_entidades()
    if ge is None or ge.empty:
        return None
    row = ge[ge["NOMBRE_ESTADO"] == nombre_estado]
    if row.empty:
        return None
    try:
        return int(row.iloc[0]["CODIGO_ENT"])
    except Exception:
        return None

@st.cache_data(show_spinner=False)
def _dummy():
    return None

@st.cache_data(show_spinner=False)
def lista_municipios(estado_nombre):
    cod = _cod_estado(estado_nombre)
    gm = load_gdf(PATH_MUN, ["Polygon", "MultiPolygon"], layer_name="Municipios")
    if gm is None or gm.empty or cod is None:
        return []
    col_ent = pick_first_existing_column(gm, ["ENTIDAD","CVE_ENT","CVE_ENTI"])
    col_nom = pick_first_existing_column(gm, ["NOM_MUN","NOMBRE","MUNICIPIO","NOM_MPIO"])
    if col_ent is None or col_nom is None:
        return []
    vals = gm[gm[col_ent]==cod][col_nom].dropna().map(clean_text).unique().tolist()
    return sorted(vals)

@st.cache_data(show_spinner=False)
def lista_dl(estado_nombre):
    cod = _cod_estado(estado_nombre)
    gd = load_gdf(PATH_DL, ["Polygon", "MultiPolygon"], layer_name="Distritos Locales")
    if gd is None or gd.empty or cod is None:
        return []
    col_ent = pick_first_existing_column(gd, ["ENTIDAD","CVE_ENT","CVE_ENTI"])
    col_d   = pick_first_existing_column(gd, ["DISTRITO_L","DIST_LOC","CVE_DIST"])
    if col_ent is None or col_d is None:
        return []
    vals = gd[gd[col_ent]==cod][col_d].dropna().unique().tolist()
    try:
        return sorted(int(v) for v in vals)
    except Exception:
        return sorted(vals)

@st.cache_data(show_spinner=False)
def lista_df(estado_nombre):
    cod = _cod_estado(estado_nombre)
    gd = load_gdf(PATH_DF, ["Polygon", "MultiPolygon"], layer_name="Distritos Federales")
    if gd is None or gd.empty or cod is None:
        return []
    col_ent = pick_first_existing_column(gd, ["ENTIDAD","CVE_ENT","CVE_ENTI"])
    col_d   = pick_first_existing_column(gd, ["DISTRITO_F","DIST_FED","CVE_DIST"])
    if col_ent is None or col_d is None:
        return []
    vals = gd[gd[col_ent]==cod][col_d].dropna().unique().tolist()
    try:
        return sorted(int(v) for v in vals)
    except Exception:
        return sorted(vals)

@st.cache_data(show_spinner=False)
def lista_secciones(estado_nombre, municipio_nombre=None, dl_sel=None, df_sel=None, limit=30000):
    cod = _cod_estado(estado_nombre)
    gs = load_gdf(PATH_SEC, ["Polygon","MultiPolygon"], layer_name="Secciones")
    if gs is None or gs.empty or cod is None:
        return []
    col_ent = pick_first_existing_column(gs, ["ENTIDAD","CVE_ENT","CVE_ENTI"])
    col_s   = pick_first_existing_column(gs, ["SECCION","SECC","CVE_SECC"])
    if not col_ent or not col_s:
        return []
    gs = gs[gs[col_ent]==cod].copy()
    if gs.empty:
        return []

    # 🔹 Municipio (recorte espacial; más robusto que por nombre)
    if municipio_nombre and municipio_nombre not in ("(Selecciona)", "(TODOS)"):
        gm = load_gdf(PATH_MUN, ["Polygon","MultiPolygon"], layer_name="Municipios")
        if gm is not None and not gm.empty:
            c_ent = pick_first_existing_column(gm, ["ENTIDAD","CVE_ENT","CVE_ENTI"])
            c_nom = pick_first_existing_column(gm, ["NOM_MUN","NOMBRE","MUNICIPIO","NOM_MPIO"])
            if c_ent and c_nom:
                gm_sel = gm[(gm[c_ent]==cod) & (gm[c_nom]==municipio_nombre)]
                if not gm_sel.empty:
                    gs = gpd.sjoin(gs, gm_sel[["geometry"]], predicate="intersects", how="inner") \
                           .drop(columns=["index_right"], errors="ignore")

    # 🔹 Distrito Local (recorte espacial)
    if dl_sel and dl_sel not in ("(Selecciona)", "(TODOS)"):
        gd = load_gdf(PATH_DL, ["Polygon","MultiPolygon"], layer_name="Distritos Locales")
        if gd is not None and not gd.empty:
            c_ent = pick_first_existing_column(gd, ["ENTIDAD","CVE_ENT","CVE_ENTI","CVEGEO","CVEGEO_ENT"])
            c_d   = pick_first_existing_column(gd, ["DISTRITO_L","DIST_LOC","CVE_DIST"])
            if c_ent and c_d:
                try: v = int(dl_sel)
                except: v = dl_sel
                gd_sel = gd[(gd[c_ent]==cod) & (gd[c_d]==v)]
                if not gd_sel.empty:
                    gs = gpd.sjoin(gs, gd_sel[["geometry"]], predicate="intersects", how="inner") \
                           .drop(columns=["index_right"], errors="ignore")

    # 🔹 Distrito Federal (recorte espacial)
    if df_sel and df_sel not in ("(Selecciona)", "(TODOS)"):
        gf = load_gdf(PATH_DF, ["Polygon","MultiPolygon"], layer_name="Distritos Federales")
        if gf is not None and not gf.empty:
            c_ent = pick_first_existing_column(gf, ["ENTIDAD","CVE_ENT","CVE_ENTI","CVEGEO","CVEGEO_ENT"])
            c_d   = pick_first_existing_column(gf, ["DISTRITO_F","DIST_FED","CVE_DIST"])
            if c_ent and c_d:
                try: v = int(df_sel)
                except: v = df_sel
                gf_sel = gf[(gf[c_ent]==cod) & (gf[c_d]==v)]
                if not gf_sel.empty:
                    gs = gpd.sjoin(gs, gf_sel[["geometry"]], predicate="intersects", how="inner") \
                           .drop(columns=["index_right"], errors="ignore")

    if gs.empty:
        return []
    vals = gs[col_s].dropna().unique().tolist()
    try:
        vals = sorted(int(v) for v in vals)
    except Exception:
        vals = sorted(vals)
    return vals[:limit]

# =========================
# Individuos
# =========================
@st.cache_data(show_spinner=False)
def load_individuos():
    if not os.path.exists(ARCHIVO_INDIVIDUOS):
        return pd.DataFrame()
    # CSV primero; si falla, intenta Excel
    try:
        raw = pd.read_csv(ARCHIVO_INDIVIDUOS, encoding="cp1252", encoding_errors="replace", low_memory=False)
    except Exception:
        try:
            raw = pd.read_excel(ARCHIVO_INDIVIDUOS, engine="openpyxl")
        except Exception:
            try:
                raw = pd.read_excel(ARCHIVO_INDIVIDUOS)
            except Exception as e:
                st.error(f"⚠️ Error al leer el archivo principal:\n{e}")
                return pd.DataFrame()
    df = sanitize_dataframe_text(raw.copy())
    if "anio_nac" in df.columns:
        df["anio_nac"] = pd.to_numeric(df["anio_nac"], errors="coerce")
        df["edad"] = datetime.now().year - df["anio_nac"]
    return df

# =========================
# Dibujo (helpers)
# =========================
def add_polygons_with_hover(
    m, gdf, layer_name, label_field,
    fill_color="#3182bd", fill_opacity=0.35,
    line_color="black", line_weight=1
):
    if gdf is None or gdf.empty:
        return
    g = _make_valid(gdf).copy()
    if label_field in g.columns:
        g[label_field] = g[label_field].map(clean_text)
    lname = clean_text(layer_name)
    lalias = clean_text(label_field)

    folium.GeoJson(
        g,
        name=lname,
        style_function=lambda feat: {
            "fillColor": fill_color,
            "color": line_color,
            "weight": line_weight,
            "fillOpacity": fill_opacity,
        },
        tooltip=folium.GeoJsonTooltip(fields=[label_field], aliases=[lalias])
    ).add_to(m)

def add_polygon_centroid_labels(
    m, gdf, label_field, layer_group_name="Etiquetas",
    text_color="black", font_size="11px", max_labels=3000
):
    if gdf is None or gdf.empty:
        return
    group = folium.FeatureGroup(name=layer_group_name, show=True)
    cnt = 0
    for _, row in gdf.iterrows():
        if cnt >= max_labels:
            break
        geom = row.geometry
        if geom is None or geom.is_empty:
            continue
        c = geom.centroid
        if not isinstance(c, Point) or c.is_empty:
            continue
        txt = clean_text(row.get(label_field, ""))
        if not txt:
            continue
        icon = folium.DivIcon(
            html=f"""
            <div style="color:{text_color};font-size:{font_size};font-weight:600;
                text-shadow:1px 1px 2px #ffffff;white-space:nowrap;">{html.escape(txt)}</div>
            """
        )
        folium.Marker(location=[c.y, c.x], icon=icon).add_to(group)
        cnt += 1
    if cnt > 0:
        group.add_to(m)

def add_points_cluster_from_df(
    m, df, lat_col="y", lon_col="x",
    popup_cols=("nombre_completo","municipio","sexo","anio_nac","colonia"),
    layer_name="Individuos", color="black", max_points=40000
):
    if df is None or df.empty or lat_col not in df.columns or lon_col not in df.columns:
        return
    pts = df.dropna(subset=[lat_col, lon_col]).copy()
    if pts.empty:
        return
    if len(pts) > max_points:
        pts = pts.sample(n=max_points, random_state=42)
        st.info(f"ℹ️ Individuos: muestreados {max_points} de {len(df)} para rendimiento.")
    cluster = MarkerCluster(name=layer_name, show=True)
    cluster.add_to(m)
    for _, r in pts.iterrows():
        try:
            popup_html = "<b>Registro</b><br>"
            for c in popup_cols:
                if c in r.index:
                    popup_html += f"<b>{html.escape(c)}:</b> {safe_str(r[c])}<br>"
            folium.CircleMarker(
                location=[float(r[lat_col]), float(r[lon_col])],
                radius=3, color=color, fill=True, fill_opacity=0.7, popup=popup_html
            ).add_to(cluster)
        except Exception:
            continue

def fit_bounds_gdf(m, gdf):
    if gdf is None or gdf.empty:
        return
    minx, miny, maxx, maxy = gdf.total_bounds
    if all(pd.notna([minx, miny, maxx, maxy])) and (minx != maxx) and (miny != maxy):
        m.fit_bounds([[miny, minx], [maxy, maxx]])

def _expand_bounds_for_points(bounds, min_span=0.02):
    if not bounds:
        return None
    (minx, miny, maxx, maxy) = bounds
    span_x = maxx - minx
    span_y = maxy - miny
    if span_x < min_span:
        cx = (minx + maxx) / 2.0
        minx = cx - min_span/2.0
        maxx = cx + min_span/2.0
    if span_y < min_span:
        cy = (miny + maxy) / 2.0
        miny = cy - min_span/2.0
        maxy = cy + min_span/2.0
    return [[miny, minx], [maxy, maxx]]

def bounds_from_gdf(gdf):
    if gdf is None or gdf.empty:
        return None
    minx, miny, maxx, maxy = gdf.total_bounds
    return _expand_bounds_for_points((minx, miny, maxx, maxy), min_span=0.02)

# =========================
# Helpers de localidades con filtros (Mpio / DL / DF)
# =========================
@st.cache_data(show_spinner=False)
def _localidades_base(estado_nombre, municipio_nombre=None, dl_sel=None, df_sel=None):
    """
    Devuelve GeoDataFrame de localidades del estado con filtros opcionales
    por municipio y/o distritos (local/federal). Sin muestreo.
    """
    g = load_gdf(PATH_LOC, layer_name="Localidades")
    if g is None or g.empty or estado_nombre in (None, "(Selecciona)", "(TODOS)"):
        return g.iloc[0:0]

    # Normaliza nombres esperados
    rename_map = {}
    if "TOTAL DE VIVIENDAS HABITADAS" in g.columns and "VIVIENDAS_HAB" not in g.columns:
        rename_map["TOTAL DE VIVIENDAS HABITADAS"] = "VIVIENDAS_HAB"
    if "POB_TOTAL" not in g.columns:
        for alt in ["POBTOT", "POB"]:
            if alt in g.columns:
                rename_map[alt] = "POB_TOTAL"
                break
    if rename_map:
        g = g.rename(columns=rename_map)

    # Filtro por estado
    cod = _cod_estado(estado_nombre)
    if cod is None:
        return g.iloc[0:0]
    if "CVE_ENT" in g.columns:
        g = g[g["CVE_ENT"] == cod].copy()
    elif "NOM_ENT" in g.columns:
        g = g[g["NOM_ENT"] == estado_nombre].copy()
    if g.empty:
        return g

    # Municipio (si hay columna)
    if municipio_nombre and municipio_nombre not in ("(Selecciona)", "(TODOS)"):
        if "NOM_MUN" in g.columns:
            g["__NOM_MUN_NORM__"] = g["NOM_MUN"].astype(str).map(_norm_name)
            g = g[g["__NOM_MUN_NORM__"] == _norm_name(municipio_nombre)].copy()
            if g.empty:
                return g
        else:
            gm = load_gdf(PATH_MUN, ["Polygon","MultiPolygon"], layer_name="Municipios")
            if gm is not None and not gm.empty:
                col_ent = pick_first_existing_column(gm, ["ENTIDAD","CVE_ENT","CVE_ENTI"])
                col_nom = pick_first_existing_column(gm, ["NOM_MUN","NOMBRE","MUNICIPIO","NOM_MPIO"])
                if col_ent and col_nom:
                    gm = gm[(gm[col_ent]==cod) & (gm[col_nom]==municipio_nombre)]
                    if not gm.empty:
                        g = gpd.sjoin(g, gm[["geometry"]], predicate="within", how="inner").drop(columns=["index_right"], errors="ignore")

    # Distrito Local
    if dl_sel and dl_sel not in ("(Selecciona)", "(TODOS)"):
        gd = load_gdf(PATH_DL, ["Polygon","MultiPolygon"], layer_name="Distritos Locales")
        if gd is not None and not gd.empty:
            col_ent = pick_first_existing_column(gd, ["ENTIDAD","CVE_ENT","CVE_ENTI","CVEGEO","CVEGEO_ENT"])
            col_d   = pick_first_existing_column(gd, ["DISTRITO_L","DIST_LOC","CVE_DIST"])
            if col_ent and col_d:
                try:
                    v = int(dl_sel)
                except:
                    v = dl_sel
                gd = gd[(gd[col_ent]==cod) & (gd[col_d]==v)]
                if not gd.empty:
                    g = gpd.sjoin(g, gd[["geometry"]], predicate="within", how="inner").drop(columns=["index_right"], errors="ignore")

    # Distrito Federal
    if df_sel and df_sel not in ("(Selecciona)", "(TODOS)"):
        gf = load_gdf(PATH_DF, ["Polygon","MultiPolygon"], layer_name="Distritos Federales")
        if gf is not None and not gf.empty:
            col_ent = pick_first_existing_column(gf, ["ENTIDAD","CVE_ENT","CVE_ENTI","CVEGEO","CVEGEO_ENT"])
            col_d   = pick_first_existing_column(gf, ["DISTRITO_F","DIST_FED","CVE_DIST"])
            if col_ent and col_d:
                try:
                    v = int(df_sel)
                except:
                    v = df_sel
                gf = gf[(gf[col_ent]==cod) & (gf[col_d]==v)]
                if not gf.empty:
                    g = gpd.sjoin(g, gf[["geometry"]], predicate="within", how="inner").drop(columns=["index_right"], errors="ignore")

    return _make_valid(g)

@st.cache_data(show_spinner=False)
def lista_localidades(estado_nombre, municipio_nombre=None, dl_sel=None, df_sel=None, limit=5000):
    g = _localidades_base(estado_nombre, municipio_nombre, dl_sel, df_sel)
    if g is None or g.empty or "NOM_LOC" not in g.columns:
        return []
    noms = sorted(g["NOM_LOC"].dropna().astype(str).unique().tolist())
    return noms[:limit]

@st.cache_data(show_spinner=False)
def localidades_por_estado_municipio(estado_nombre, municipio_nombre=None, dl_sel=None, df_sel=None, max_points=80000):
    g = _localidades_base(estado_nombre, municipio_nombre, dl_sel, df_sel)
    if g is None or g.empty:
        return g
    total = len(g)
    if total > max_points:
        g = g.sample(n=max_points, random_state=42)
        st.info(f"Localidades: muestreadas {max_points} de {total} para rendimiento.")
    return _make_valid(g)

# =========================
# Socioelectoral: loaders y agregadores
# =========================

def _norm_cols(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    df.columns = [
        unicodedata.normalize("NFKD", c).encode("ascii","ignore").decode("ascii")
        for c in df.columns
    ]
    df.columns = [re.sub(r"[^a-zA-Z0-9]+","_", c).strip("_").lower() for c in df.columns]
    return df

def _is_excel_file(path):
    try:
        with open(path, "rb") as f:
            head = f.read(4)
        return head.startswith(b"PK") or os.path.splitext(path)[1].lower() in (".xlsx", ".xls")
    except Exception:
        return os.path.splitext(path)[1].lower() in (".xlsx", ".xls")

def _read_csv_with_autoskip(path, max_skip=25, **kw):
    import pandas as _pd

    def _rcsv(**k):
        k.pop("low_memory", None)  
        k.setdefault("engine", "python")
        k.setdefault("encoding", "utf-8-sig")
        k.setdefault("encoding_errors", "replace")
        return _pd.read_csv(path, **k)

    # 1) autodetect con sep=None
    try:
        df = _rcsv(sep=None, **kw)
        if df.shape[1] >= 2:
            return df
    except Exception:
        pass

    # 2) separadores comunes
    for sep in [",",";","\t","|"]:
        try:
            df = _rcsv(sep=sep, **kw)
            if df.shape[1] >= 2:
                return df
        except Exception:
            continue

    # 3) saltos de filas basura + distintos separadores
    for skip in range(1, max_skip+1):
        for sep in [None, ",", ";", "\t", "|"]:
            try:
                if sep is None:
                    df = _rcsv(skiprows=skip, sep=None, **kw)
                else:
                    df = _rcsv(skiprows=skip, sep=sep, **kw)
                if df.shape[1] >= 2:
                    return df
            except Exception:
                continue

    return pd.DataFrame()

def _read_table_smart(path, **kw):
    """
    Lee CSV o Excel aunque el archivo tenga la extensión equivocada,
    o traiga filas basura antes del encabezado.
    """
    if not os.path.exists(path):
        return pd.DataFrame()

    # 1) Si huele a Excel, lee como Excel primero
    if _is_excel_file(path):
        try:
            return pd.read_excel(path, **kw)
        except Exception:
            pass 

    # 2) CSV robusto
    df = _read_csv_with_autoskip(path, **kw)
    if df.shape[1] >= 2:
        return df

    # 3) Último intento: quizá es Excel con extensión .csv
    try:
        return pd.read_excel(path, **kw)
    except Exception:
        return pd.DataFrame()

def _z(s, n):
    try:
        return str(int(s)).zfill(n)
    except Exception:
        s = str(s).strip().strip("'").strip()
        return s.zfill(n) if s else None

# ------- PREP 2024 (PRESIDENCIA)

COAL_FAM = ["pan","pri","prd","pan_pri_prd","pan_pri","pan_prd","pri_prd"]
COAL_SHH = ["pvem","pt","morena","pvem_pt_morena","pvem_pt","pvem_morena","pt_morena"]
COAL_MC  = ["mc"]

def _read_pres2024_csv(path):
    """
    Encuentra la fila que empieza con 'CLAVE_CASILLA' y lee desde ahí.
    Usa engine='python' (sin low_memory) y sep=None para sniffear el separador.
    """
    if not os.path.exists(path):
        return pd.DataFrame()

    hdr = None
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        for i, line in enumerate(f):
            if "CLAVE_CASILLA" in line.upper():
                hdr = i
                break

    readkw = dict(engine="python", encoding="utf-8-sig", encoding_errors="replace", sep=None)

    try:
        if hdr is None:
            return pd.read_csv(path, **readkw)
        else:
            return pd.read_csv(path, skiprows=hdr, **readkw)
    except Exception:
        try:
            return pd.read_csv(path, engine="python", encoding="utf-8-sig",
                               encoding_errors="replace", sep=",")
        except Exception:
            return pd.DataFrame()

@st.cache_data(show_spinner=False)
def load_prep_pres2024():
    ext = os.path.splitext(PATH_PRES2024)[1].lower()
    if ext == ".csv":
        df = _read_pres2024_csv(PATH_PRES2024)
    else:
        df = _read_table_smart(PATH_PRES2024)

    if df.empty:
        return (pd.DataFrame(),) * 5

    df = _norm_cols(df)

    # columnas claves
    col_ent = pick_first_existing_column(df, [
        "id_entidad", "entidad", "cve_ent", "cve_entidad", "cvegeo_ent"
    ])
    col_sec = pick_first_existing_column(df, [
        "seccion", "id_seccion", "cve_secc", "cve_seccion", "secc"
    ])
    if not col_ent or not col_sec:
        st.warning("PRES_2024.csv: no se encontraron columnas de entidad/sección (revisa nombres).")
        return (pd.DataFrame(),) * 5

    # normaliza coaliciones a snake_case
    rep = {
    "pan-pri-prd":"pan_pri_prd", "pan-pri":"pan_pri", "pan-prd":"pan_prd", "pri-prd":"pri_prd",
    "pvem-pt-morena":"pvem_pt_morena"
    }
    df = df.rename(columns={k:v for k,v in rep.items() if k in df.columns})

    # asegurar que las columnas de votos existen
    def _ensure_cols(cols):
        return [c for c in cols if c in df.columns]

    fam_cols = _ensure_cols(COAL_FAM)
    shh_cols = _ensure_cols(COAL_SHH)
    mc_cols  = _ensure_cols(COAL_MC)

    for c in fam_cols + shh_cols + mc_cols:
        df[c] = pd.to_numeric(df[c], errors="coerce").fillna(0).astype("Int64")

    grp = df.groupby([col_ent, col_sec], as_index=False)[fam_cols+shh_cols+mc_cols].sum()

    grp["votos_fam"] = grp[fam_cols].sum(axis=1) if fam_cols else 0
    grp["votos_shh"] = grp[shh_cols].sum(axis=1) if shh_cols else 0
    grp["votos_mc"]  = grp[mc_cols].sum(axis=1)  if mc_cols else 0
    grp["votos_validos"] = grp[["votos_fam","votos_shh","votos_mc"]].sum(axis=1)

    def _winner_row(r):
        trio = {"Morena-PT-PVEM": r["votos_shh"], "PAN-PRI-PRD": r["votos_fam"], "MC": r["votos_mc"]}
        orden = sorted(trio.items(), key=lambda kv: kv[1], reverse=True)
        ganador, v1 = orden[0]
        v2 = orden[1][1] if len(orden) > 1 else 0
        margen = ( (v1 - v2) / r["votos_validos"] * 100.0 ) if r["votos_validos"] else 0.0
        return pd.Series({
            "GANADOR_2024": ganador,
            "MARGEN_PP_2024": round(margen, 2),
            "VOTOS_VALIDOS_2024": int(r["votos_validos"]),
            "VOTOS_SHH_2024": int(r["votos_shh"]),
            "VOTOS_FAM_2024": int(r["votos_fam"]),
            "VOTOS_MC_2024": int(r["votos_mc"]),
        })

    sec_sum = pd.concat([grp[[col_ent, col_sec]], grp.apply(_winner_row, axis=1)], axis=1)
    sec_sum = sec_sum.rename(columns={col_ent:"CVE_ENT", col_sec:"SECCION"})
    # Asegura tipos
    sec_sum["CVE_ENT"] = sec_sum["CVE_ENT"].apply(lambda x: _z(x,2))
    sec_sum["SECCION"] = sec_sum["SECCION"].apply(lambda x: int(x))

    # ----- subidas de nivel (mapa de sección -> mun/dl/df/ent)
    gs = load_gdf(PATH_SEC, ["Polygon","MultiPolygon"], layer_name="Secciones")
    if gs is None or gs.empty:
        return sec_sum, pd.DataFrame(), pd.DataFrame(), pd.DataFrame(), pd.DataFrame()

    c_ent_s = pick_first_existing_column(gs, ["CVE_ENT","ENTIDAD","CVE_ENTI"])
    c_sec_s = pick_first_existing_column(gs, ["SECCION","SECC","CVE_SECC"])
    c_mun_s = pick_first_existing_column(gs, ["CVE_MUN","MUNICIPIO","MUN","CVE_MPIO"])
    c_dl_s  = pick_first_existing_column(gs, ["DISTRITO_L","DIST_LOC","CVE_DIST_L","CVE_DISTL"])
    c_df_s  = pick_first_existing_column(gs, ["DISTRITO_F","DIST_FED","CVE_DIST_F","CVE_DISTF"])

    keep = [c for c in [c_ent_s,c_sec_s,c_mun_s,c_dl_s,c_df_s] if c]
    lu = gs[keep].copy()
    lu = lu.rename(columns={
        c_ent_s:"CVE_ENT",
        c_sec_s:"SECCION",
        c_mun_s:"CVE_MUN",
        c_dl_s:"DL",
        c_df_s:"DF"
    })
    lu["CVE_ENT"] = lu["CVE_ENT"].apply(lambda x: _z(x,2))
    if "CVE_MUN" in lu.columns:
        lu["CVE_MUN"] = lu["CVE_MUN"].apply(lambda x: _z(x,3))

    sec_full = sec_sum.merge(lu, on=["CVE_ENT","SECCION"], how="left")

    def _agg_and_winner(df, keys):
        if df.empty: 
            return pd.DataFrame()
        agg = df.groupby(keys, as_index=False)[["VOTOS_SHH_2024","VOTOS_FAM_2024","VOTOS_MC_2024"]].sum()
        agg["VOTOS_VALIDOS_2024"] = agg[["VOTOS_SHH_2024","VOTOS_FAM_2024","VOTOS_MC_2024"]].sum(axis=1)
        def _w(r):
            trio = {"Morena-PT-PVEM": r["VOTOS_SHH_2024"], "PAN-PRI-PRD": r["VOTOS_FAM_2024"], "MC": r["VOTOS_MC_2024"]}
            orden = sorted(trio.items(), key=lambda kv: kv[1], reverse=True)
            ganador, v1 = orden[0]
            v2 = orden[1][1] if len(orden) > 1 else 0
            margen = ( (v1 - v2) / r["VOTOS_VALIDOS_2024"] * 100.0 ) if r["VOTOS_VALIDOS_2024"] else 0.0
            return pd.Series({"GANADOR_2024": ganador, "MARGEN_PP_2024": round(margen,2)})
        agg = pd.concat([agg, agg.apply(_w, axis=1)], axis=1)
        return agg

    has_mun = ("CVE_MUN" in sec_full.columns)
    has_dl  = ("DL" in sec_full.columns)
    has_df  = ("DF" in sec_full.columns)

    mun_sum = _agg_and_winner(sec_full.dropna(subset=["CVE_MUN"]), ["CVE_ENT","CVE_MUN"]) if has_mun else pd.DataFrame()
    dl_sum  = _agg_and_winner(sec_full.dropna(subset=["DL"]),       ["CVE_ENT","DL"])      if has_dl  else pd.DataFrame()
    df_sum  = _agg_and_winner(sec_full.dropna(subset=["DF"]),       ["CVE_ENT","DF"])      if has_df  else pd.DataFrame()
    ent_sum = _agg_and_winner(sec_full, ["CVE_ENT"])

    # Fallback: si no hubo secciones válidas, calcula ENT directamente
    if sec_sum.empty:
        agg = df.groupby(col_ent, as_index=False)[fam_cols+shh_cols+mc_cols].sum()
        agg["votos_fam"] = agg[fam_cols].sum(axis=1) if fam_cols else 0
        agg["votos_shh"] = agg[shh_cols].sum(axis=1) if shh_cols else 0
        agg["votos_mc"]  = agg[mc_cols].sum(axis=1)  if mc_cols else 0
        agg["votos_validos"] = agg[["votos_fam","votos_shh","votos_mc"]].sum(axis=1)
        ent_sum = pd.concat([agg[[col_ent]], agg.apply(lambda r: _winner_row(r), axis=1)], axis=1)
        ent_sum = ent_sum.rename(columns={col_ent:"CVE_ENT"})
        ent_sum["CVE_ENT"] = ent_sum["CVE_ENT"].apply(lambda x: _z(x,2))

    return sec_sum, mun_sum, dl_sum, df_sum, ent_sum

# ------- CONEVAL IRS

def _find_first(df, patterns):
    cols = df.columns
    for p in patterns:
        rgx = re.compile(p, re.I)
        hits = [c for c in cols if rgx.search(c)]
        if hits:
            return hits[0]
    return None

@st.cache_data(show_spinner=False)
def load_irs_localidades():
    if not os.path.exists(PATH_IRS_LOC):
        return pd.DataFrame()

    xls = pd.ExcelFile(PATH_IRS_LOC)
    frames = []
    for i, _ in enumerate(xls.sheet_names):
        frames.append(_norm_cols(_read_excel_header_flex(PATH_IRS_LOC, sheet_name=i)))
    df = pd.concat(frames, ignore_index=True)
    if df.empty:
        return df

    def pick_one(cols, pats_exact=(), pats_contains=()):
        # cols ya vienen normalizadas en _norm_cols()
        # 1) exacto (regex con ^$)
        for p in pats_exact:
            r = re.compile(p, re.I)
            hit = [c for c in cols if r.fullmatch(c)]
            if hit:
                return hit[0]
        # 2) contiene términos (todos)
        for terms in pats_contains:
            terms = [t.lower() for t in terms]
            for c in cols:
                txt = c.lower()
                if all(t in txt for t in terms):
                    return c
        return None

    c_loc9 = pick_one(df.columns, [r"^clave_?localidad$", r"^cve_?loc(alidad)?$"])
    c_ent  = pick_one(df.columns, [r"^clave_?ent(idad)?$", r"^cve_?ent(idad)?$"])
    c_mun  = pick_one(df.columns, [r"^clave_?mun(icipio)?$", r"^cve_?mun(icipio)?$"])
    c_loc4 = pick_one(df.columns, [r"^clave_?loc(alidad)?$", r"^cve_?loc(alidad)?$"])

    if c_loc9:
        s = df[c_loc9].astype(str).str.replace(r"\D","",regex=True).str.zfill(9)
        df["CVE_ENT"] = s.str[0:2]; df["CVE_MUN"] = s.str[2:5]; df["CVE_LOC"] = s.str[5:9]
    elif c_ent and c_mun and c_loc4:
        df["CVE_ENT"] = df[c_ent].astype(str).str.replace(r"\D","",regex=True).str.zfill(2)
        df["CVE_MUN"] = df[c_mun].astype(str).str.replace(r"\D","",regex=True).str.zfill(3)
        df["CVE_LOC"] = df[c_loc4].astype(str).str.replace(r"\D","",regex=True).str.zfill(4)
    else:
        st.warning("IRS_localidades_2020.xlsx: no pude reconstruir las claves (ent/mun/loc).")
        return pd.DataFrame()

    c_agua = pick_one(df.columns, [r"sin.*agua|no.*agua|agua"])
    c_dren = pick_one(df.columns, [r"sin.*drena|no.*drena|drena"])
    c_elec = pick_one(df.columns, [r"sin.*elec|no.*elec|elec"])
    c_irs  = pick_one(df.columns, [r"^indice.*rezago", r"^irs$"])
    c_grd  = pick_one(df.columns, [r"^grado", r"^categoria"])

    for c in [c_agua, c_dren, c_elec, c_irs]:
        if c in df.columns:
            df[c] = pd.to_numeric(df[c].astype(str).str.replace(",", "", regex=False), errors="coerce")

    out_cols = ["CVE_ENT","CVE_MUN","CVE_LOC"]
    rename = {}
    if c_agua: out_cols.append(c_agua); rename[c_agua] = "PCT_SIN_AGUA"
    if c_dren: out_cols.append(c_dren); rename[c_dren] = "PCT_SIN_DRENAJE"
    if c_elec: out_cols.append(c_elec); rename[c_elec] = "PCT_SIN_ELECTRICIDAD"
    if c_irs:  out_cols.append(c_irs);  rename[c_irs]  = "IRS_2020"
    if c_grd:  out_cols.append(c_grd);  rename[c_grd]  = "IRS_GRADO_2020"

    out = df[out_cols].rename(columns=rename)

    # Asegura columnas esperadas aunque falten en el Excel
    for c in ["PCT_SIN_AGUA","PCT_SIN_DRENAJE","PCT_SIN_ELECTRICIDAD","IRS_2020","IRS_GRADO_2020"]:
        if c not in out.columns:
            out[c] = pd.NA

    return out

def _read_excel_header_flex(path, sheet_name=0):
    """
    Detecta la fila real de encabezados en las primeras ~30 filas.
    Si la primera fila de 'datos' es una línea descriptiva (mucho texto tipo
    'Población ...', 'Indicadores ...'), la descarta.
    """
    raw = pd.read_excel(path, sheet_name=sheet_name, header=None)

    def _norm_cell(x):
        try:
            s = unicodedata.normalize("NFKD", str(x)).encode("ascii", "ignore").decode("ascii")
            s = re.sub(r"[^a-zA-Z0-9]+", "_", s).strip("_").lower()
            return s
        except Exception:
            return ""

    header_row = None
    max_scan = min(len(raw), 30)
    for i in range(max_scan):
        row_norm = [_norm_cell(v) for v in raw.iloc[i].tolist()]
        row_str = " ".join(row_norm)
        if any(k in row_str for k in [
            "cve_ent", "clave_ent", "entidad", "entidad_federativa",
            "cve_mun", "clave_mun", "municipio", "clave_localidad", "cve_loc"
        ]):
            header_row = i
            break

    if header_row is None:
        header_row = 5  # fallback frecuente

    df = pd.read_excel(path, sheet_name=sheet_name, header=header_row)

    # ⚠️ Si la primera fila luce como "segunda cabecera" descriptiva, descártala
    if not df.empty:
        first = df.iloc[0].astype(str).str.lower()
        # muchos textos típicos de esa fila
        if (first.str.contains("indicadores|poblaci|viviendas|porcentaje").sum() >= 2) or (first.isna().sum() > (len(first)*0.40)):
            df = df.iloc[1:].reset_index(drop=True)

    return df

@st.cache_data(show_spinner=False)
def load_irs_municipios():
    # Carga hojas de ENTIDADES y MUNICIPIOS desde PATH_IRS_MUN con detección flexible
    try:
        xls = pd.ExcelFile(PATH_IRS_MUN)

        def _find_sheet(patterns):
            pat = re.compile("|".join(patterns), re.I)
            for i, nm in enumerate(xls.sheet_names):
                if pat.search(nm):
                    return i
            return None

        s_ent = _find_sheet([r"entidad", r"estado"])
        s_mun = _find_sheet([r"municipio", r"mun[ií]cipio", r"\bmpio\b"])
        ent = _read_excel_header_flex(PATH_IRS_MUN, sheet_name=(s_ent if s_ent is not None else 0))
        mun = _read_excel_header_flex(PATH_IRS_MUN, sheet_name=(s_mun if s_mun is not None else 1))
    except Exception:
        ent = _read_excel_header_flex(PATH_IRS_MUN, sheet_name=0)
        mun = _read_excel_header_flex(PATH_IRS_MUN, sheet_name=1)

    ent = _norm_cols(ent)
    mun = _norm_cols(mun)

    def pick_one(cols, pats=None, pats_exact=None, pats_contains=None,
                 cpats_exact=None, cpats_contains=None):
        # misma helper que tenías, simplificada para uso local
        cols = list(cols)
        if pats_exact is None and cpats_exact is not None:
            pats_exact = cpats_exact
        if pats_contains is None and cpats_contains is not None:
            pats_contains = cpats_contains
        if pats_exact:
            for p in pats_exact:
                r = re.compile(p, re.I)
                for c in cols:
                    if r.fullmatch(c):
                        return c
        if pats_contains:
            for terms in pats_contains:
                terms = [t.lower() for t in terms]
                for c in cols:
                    txt = c.lower()
                    if all(t in txt for t in terms):
                        return c
        if pats:
            for p in pats:
                r = re.compile(p, re.I)
                hit = [c for c in cols if r.search(c)]
                if hit:
                    return hit[0]
        return None

    # ---------- ENTIDADES ----------
    ent_df = pd.DataFrame()
    if not ent.empty:
        c_ent_code = pick_one(ent.columns,
                              cpats_exact=[r"^clave_?ent(idad)?$", r"^cve_?ent(idad)?$", r"^cvegeo(_ent)?$"],
                              cpats_contains=[["cve","ent"], ["clave","ent"]])
        c_ent_name = pick_one(ent.columns,
                              pats_exact=[r"^entidad(_federativa)?$", r"^estado$"],
                              pats_contains=[["entidad"], ["estado"]])

        c_agua = pick_one(ent.columns, [r"sin.*agua|no.*agua|agua"])
        c_dren = pick_one(ent.columns, [r"sin.*drena|no.*drena|drena"])
        c_elec = pick_one(ent.columns, [r"sin.*elec|no.*elec|elec"])
        c_irs  = pick_one(ent.columns, [r"^indice.*rezago", r"^irs$"])
        c_grd  = pick_one(ent.columns, [r"^grado", r"^categoria"])
        c_pob  = pick_one(ent.columns, [r"^pobl.*total", r"^pob"])

        ent_df = ent.copy()
        if c_ent_code:
            ent_df["CVE_ENT"] = ent_df[c_ent_code].astype(str).str.replace(r"\D","",regex=True).str.zfill(2)
        elif c_ent_name:
            ge = gdf_entidades()
            if ge is not None and not ge.empty:
                ALIASES = {
                    "mexico": "estado de mexico",
                    "edomex": "estado de mexico",
                    "distrito federal": "ciudad de mexico",
                }
                def _k(s):
                    s = _norm_name(s); return ALIASES.get(s, s)
                mapa = { _k(n): str(c).zfill(2) for n,c in zip(ge["NOMBRE_ESTADO"], ge["CODIGO_ENT"]) }
                ent_df["CVE_ENT"] = ent_df[c_ent_name].astype(str).map(lambda s: mapa.get(_k(s)))

        if "CVE_ENT" not in ent_df.columns or ent_df["CVE_ENT"].isna().all():
            st.warning("IRS (Entidades): no pude identificar la clave de entidad. Omito nivel estado.")
            ent_df = pd.DataFrame()
        else:
            for c in [c_agua, c_dren, c_elec, c_irs, c_pob]:
                if c in ent_df.columns:
                    ent_df[c] = pd.to_numeric(ent_df[c].astype(str).str.replace(",", "", regex=False), errors="coerce")
            keep = ["CVE_ENT"]; ren = {}
            if c_agua: keep.append(c_agua); ren[c_agua] = "PCT_SIN_AGUA"
            if c_dren: keep.append(c_dren); ren[c_dren] = "PCT_SIN_DRENAJE"
            if c_elec: keep.append(c_elec); ren[c_elec] = "PCT_SIN_ELECTRICIDAD"
            if c_irs:  keep.append(c_irs);  ren[c_irs]  = "IRS_2020"
            if c_grd:  keep.append(c_grd);  ren[c_grd]  = "IRS_GRADO_2020"
            if c_pob:  keep.append(c_pob);  ren[c_pob]  = "POB_2020"
            ent_df = ent_df[keep].rename(columns=ren).dropna(subset=["CVE_ENT"])

    # ---------- MUNICIPIOS ----------
    mun_df = pd.DataFrame()
    if not mun.empty:
        c_ent     = pick_one(mun.columns,
                             pats_exact=[r"^clave_?ent(idad)?$", r"^cve_?ent(idad)?$", r"^cvegeo(_ent)?$"],
                             pats_contains=[["cve","ent"], ["clave","ent"]])
        c_ent_nom = pick_one(mun.columns,
                             pats_exact=[r"^entidad(_federativa)?$", r"^estado$"],
                             pats_contains=[["entidad"], ["estado"]])
        c_mun = pick_one(mun.columns,
                         pats_exact=[r"^clave_?mun(icipio)?$", r"^cve_?mun(icipio)?$", r"^cve_?mpio$", r"^cvegeo(_mun|_mpio)?$", r"^cve_?muni$", r"^cvemun$"],
                         pats_contains=[["cve","mun"], ["clave","mpio"], ["cvegeo","mun"], ["clave","municipio"]])
        c_mun_nom = pick_one(mun.columns,
                             pats_exact=[r"^municipio$", r"^nombre(_municipio)?$", r"^nom_?mun$", r"^nom_?mpio$"],
                             pats_contains=[["nombre","municipio"], ["municipio"]])
        c_agua = pick_one(mun.columns, [r"sin.*agua|no.*agua|agua"])
        c_dren = pick_one(mun.columns, [r"sin.*drena|no.*drena|drena"])
        c_elec = pick_one(mun.columns, [r"sin.*elec|no.*elec|elec"])
        c_irs  = pick_one(mun.columns, [r"^indice.*rezago", r"^irs$"])
        c_grd  = pick_one(mun.columns, [r"^grado", r"^categoria"])
        c_pob  = pick_one(mun.columns, [r"^pobl.*total", r"^pob"])

        if c_mun:
            mun_df = mun.copy()
            val = mun_df[c_mun].astype(str).str.replace(r"\D","",regex=True)
            is_5 = (val.str.len().median() >= 5)
            if is_5:
                mun_df["_CVE_MUN5"] = val.str.zfill(5)
                mun_df["CVE_ENT"]   = mun_df["_CVE_MUN5"].str[0:2]
                mun_df["CVE_MUN"]   = mun_df["_CVE_MUN5"].str[-3:]
            else:
                if c_ent:
                    mun_df["CVE_ENT"] = mun_df[c_ent].astype(str).str.replace(r"\D","",regex=True).str.zfill(2)
                    mun_df["CVE_MUN"] = val.str.zfill(3)
                else:
                    st.info("IRS (Municipios): no se encontró 'clave_municipio' (ni variantes).")
                    mun_df = pd.DataFrame()
        elif c_mun_nom and (c_ent or c_ent_nom):
            gm = load_gdf(PATH_MUN, ["Polygon","MultiPolygon"], layer_name="Municipios")
            ge = gdf_entidades()
            if gm is not None and not gm.empty and ge is not None and not ge.empty:
                ALIASES = {
                    "mexico": "estado de mexico",
                    "edomex": "estado de mexico",
                    "cdmx": "ciudad de mexico",
                    "ciudad de mexico": "ciudad de mexico",
                    "distrito federal": "ciudad de mexico",
                    "veracruz de ignacio de la llave": "veracruz",
                    "michoacan de ocampo": "michoacan",
                    "coahuila de zaragoza": "coahuila",
                    "queretaro de arteaga": "queretaro",
                    "yucatan": "yucatan",
                    "nuevo leon": "nuevo leon",
                }
                def _k(s):
                    s = _norm_name(s); return ALIASES.get(s, s)

                ent_map = { _k(n): str(c).zfill(2) for n,c in zip(ge["NOMBRE_ESTADO"], ge["CODIGO_ENT"]) }

                cgm_ent = pick_first_existing_column(gm, ["ENTIDAD","CVE_ENT","CVE_ENTI"])
                cgm_nom = pick_first_existing_column(gm, ["NOM_MUN","NOMBRE","MUNICIPIO","NOM_MPIO"])
                cgm_mun = pick_first_existing_column(gm, ["CVE_MUN","MUN","CVE_MPIO"])

                gm2 = gm[[cgm_ent, cgm_nom, cgm_mun]].copy()
                gm2["CVE_ENT"]      = gm2[cgm_ent].apply(lambda x: _z(x,2))
                gm2["CVE_MUN"]      = gm2[cgm_mun].apply(lambda x: _z(x,3))
                gm2["__MUN_NORM__"] = gm2[cgm_nom].astype(str).map(_norm_name)

                mun_df = mun.copy()
                if c_ent:
                    mun_df["CVE_ENT"] = mun_df[c_ent].astype(str).str.replace(r"\D","",regex=True).str.zfill(2)
                else:
                    mun_df["CVE_ENT"] = mun_df[c_ent_nom].astype(str).map(lambda s: ent_map.get(_k(s)))
                mun_df["__MUN_NORM__"] = mun_df[c_mun_nom].astype(str).map(_norm_name)

                mun_df = mun_df.merge(
                    gm2[["CVE_ENT","__MUN_NORM__","CVE_MUN"]].drop_duplicates(),
                    on=["CVE_ENT","__MUN_NORM__"], how="left"
                ).dropna(subset=["CVE_ENT","CVE_MUN"])
            else:
                st.info("IRS (Municipios): no pude mapear por nombre (no hay geo de municipios).")
                mun_df = pd.DataFrame()
        else:
            st.info("IRS (Municipios): no se encontró 'clave_municipio' (ni variantes).")
            mun_df = pd.DataFrame()

        if not mun_df.empty:
            for c in [c_agua, c_dren, c_elec, c_irs, c_pob]:
                if c in mun_df.columns:
                    mun_df[c] = pd.to_numeric(mun_df[c].astype(str).str.replace(",", "", regex=False), errors="coerce")
            keep = ["CVE_ENT","CVE_MUN"]; ren = {}
            if c_agua: keep.append(c_agua); ren[c_agua] = "PCT_SIN_AGUA"
            if c_dren: keep.append(c_dren); ren[c_dren] = "PCT_SIN_DRENAJE"
            if c_elec: keep.append(c_elec); ren[c_elec] = "PCT_SIN_ELECTRICIDAD"
            if c_irs:  keep.append(c_irs);  ren[c_irs]  = "IRS_2020"
            if c_grd:  keep.append(c_grd);  ren[c_grd]  = "IRS_GRADO_2020"
            if c_pob:  keep.append(c_pob);  ren[c_pob]  = "POB_2020"
            mun_df = mun_df[keep].rename(columns=ren).dropna(subset=["CVE_ENT","CVE_MUN"])
        else:
            mun_df = pd.DataFrame()

    return ent_df, mun_df

@st.cache_data(show_spinner=False)
def enriched_localities_for_state(cve_ent:str):
    """Devuelve localidades del estado con merge IRS localidad y campos de POB_TOTAL (si existen)."""
    g = load_gdf(PATH_LOC, layer_name="Localidades")
    if g is None or g.empty: 
        return g
    # filtro por estado
    c_ent = pick_first_existing_column(g, ["CVE_ENT","ENTIDAD","CVE_ENTI"])
    if not c_ent:
        return g.iloc[0:0]
    g = g[g[c_ent].apply(lambda x: _z(x,2)) == _z(cve_ent,2)].copy()

    # claves para merge con IRS loc
    c_mun = pick_first_existing_column(g, ["CVE_MUN","MUN","CVE_MPIO"])
    c_loc = pick_first_existing_column(g, ["CVE_LOC","LOC","CVE_LOCL"])
    if not (c_mun and c_loc):
        return g.iloc[0:0]

    g["CVE_ENT"] = g[c_ent].apply(lambda x: _z(x,2))
    g["CVE_MUN"] = g[c_mun].apply(lambda x: _z(x,3))
    g["CVE_LOC"] = g[c_loc].apply(lambda x: _z(x,4))

    # poblacion/viviendas si existen
    if "POB_TOTAL" in g.columns:
        g["POB_TOTAL"] = pd.to_numeric(g["POB_TOTAL"], errors="coerce")
    elif "POBTOT" in g.columns:
        g["POB_TOTAL"] = pd.to_numeric(g["POBTOT"], errors="coerce")
    else:
        g["POB_TOTAL"] = pd.NA

    irs_loc = load_irs_localidades()
    if not irs_loc.empty:
        g = g.merge(irs_loc, on=["CVE_ENT","CVE_MUN","CVE_LOC"], how="left")

    return g

def _weighted_means(df, weight_col, cols):
    out = {}
    w = pd.to_numeric(df.get(weight_col, pd.Series(1, index=df.index)), errors="coerce").fillna(1.0)
    wsum = w.sum()
    for c in cols:
        v = pd.to_numeric(df.get(c, pd.Series(pd.NA, index=df.index)), errors="coerce")
        m = float((v*w).sum()/wsum) if wsum and v.notna().any() else None
        out[c] = None if m is None else round(m, 2)
    return out

# ===== Necesidades: ranking y formateo =====
def _fmt_pct(x):
    try:
        return None if pd.isna(x) else round(float(x), 1)
    except Exception:
        return None

def _rank_needs_row(row, cols_map=None):
    """
    cols_map: lista de (columna, etiqueta legible)
      p.ej: [("PCT_SIN_AGUA","Sin agua"), ("PCT_SIN_DRENAJE","Sin drenaje"), ("PCT_SIN_ELECTRICIDAD","Sin electricidad")]
    Devuelve dict con NECESIDAD_1/2/3 (ej. "Sin agua: 12.3%"), y NECESIDAD_TOP_NAME/PCT.
    """
    if cols_map is None:
        cols_map = [
            ("PCT_SIN_AGUA", "Sin agua"),
            ("PCT_SIN_DRENAJE", "Sin drenaje"),
            ("PCT_SIN_ELECTRICIDAD", "Sin electricidad"),
        ]
    pares = []
    for c, label in cols_map:
        v = _fmt_pct(row.get(c))
        if v is not None:
            pares.append((label, v))
    if not pares:
        return {
            "NECESIDAD_1": "", "NECESIDAD_2": "", "NECESIDAD_3": "",
            "NECESIDAD_TOP_NAME": "", "NECESIDAD_TOP_PCT": None
        }
    # ordena desc por porcentaje
    pares.sort(key=lambda kv: kv[1], reverse=True)
    # arma textos
    top_txt = [f"{lbl}: {val}%" for (lbl, val) in pares[:3]]
    out = {
        "NECESIDAD_1": top_txt[0] if len(top_txt) > 0 else "",
        "NECESIDAD_2": top_txt[1] if len(top_txt) > 1 else "",
        "NECESIDAD_3": top_txt[2] if len(top_txt) > 2 else "",
        "NECESIDAD_TOP_NAME": pares[0][0],
        "NECESIDAD_TOP_PCT": pares[0][1]
    }
    return out

def _add_need_rankings(df):
    """Agrega columnas NECESIDAD_1/2/3 y NECESIDAD_TOP_* si existen los % de servicios."""
    if df is None or df.empty:
        return df
    cols = {"PCT_SIN_AGUA","PCT_SIN_DRENAJE","PCT_SIN_ELECTRICIDAD"}
    if not (cols & set(df.columns)):
        # nada que calcular
        for c in ["NECESIDAD_1","NECESIDAD_2","NECESIDAD_3","NECESIDAD_TOP_NAME","NECESIDAD_TOP_PCT"]:
            df[c] = ""
        return df
    vals = df.apply(lambda r: _rank_needs_row(r), axis=1)
    df = pd.concat([df, vals.apply(pd.Series)], axis=1)
    return df

# ------- Tooltips / popups multi-campo

def add_polygons_with_hover_multi(
    m, gdf, layer_name, fields_and_aliases, 
    style=None, highlight=None
):
    """fields_and_aliases: [("NOMBRE","Nombre"), ("GANADOR_2024","Ganador 2024"), ...]
       Ahora: si falta un campo, lo crea vacío para que Folium no lance AssertionError.
    """
    if gdf is None or gdf.empty:
        return

    g = _make_valid(gdf).copy()

    # Asegura que TODOS los campos pedidos existan (si no, crea columna vacía)
    requested_fields = [c for c, _ in fields_and_aliases]
    for c in requested_fields:
        if c not in g.columns:
            g[c] = ""  # placeholder vacío para tooltips

    # Limpia texto sólo en columnas object
    for c, _ in fields_and_aliases:
        if c in g.columns and g[c].dtype == "O":
            g[c] = g[c].map(clean_text)

    name = clean_text(layer_name)

    def _style(_):
        return {
            "fillColor": (style or {}).get("fillColor", "#3182bd"),
            "color": (style or {}).get("color", "black"),
            "weight": (style or {}).get("weight", 1),
            "fillOpacity": (style or {}).get("fillOpacity", 0.35),
        }

    try:
        folium.GeoJson(
            g,
            name=name,
            style_function=_style,
            highlight_function=(lambda f: {"weight": 3, "color": "#333"}) if highlight else None,
            tooltip=folium.GeoJsonTooltip(
                fields=[c for c, _ in fields_and_aliases],
                aliases=[a for _, a in fields_and_aliases],
                sticky=True,
            ),
        ).add_to(m)
    except AssertionError:
        # Último recurso: si algo falla, muestra sólo los campos que sí existen
        ok_pairs = [(c, a) for c, a in fields_and_aliases if c in g.columns]
        if not ok_pairs:
            ok_pairs = [("id", "ID")] if "id" in g.columns else []
        folium.GeoJson(
            g,
            name=name,
            style_function=_style,
            tooltip=folium.GeoJsonTooltip(
                fields=[c for c, _ in ok_pairs],
                aliases=[a for _, a in ok_pairs],
                sticky=True,
            ),
        ).add_to(m)

# =========================
# APP
# =========================
if login():
    # Depuración opcional de estructura original
    debug_geojson_structure()

    # Botón para limpiar caché y recargar capas
    if st.sidebar.button("🔄 Recargar capas (limpiar caché)"):
        st.cache_data.clear()
        st.rerun()

    st.title("📊 Panel de Datos — México")

    df = load_individuos()

    # ------------- Filtros (Individuos) en sidebar -------------
    st.sidebar.header("🎛️ Filtros de individuos")
    with st.sidebar.expander("👤 Demográficos", expanded=False):
        sexo_sel = st.multiselect("Sexo", sorted(df["sexo"].dropna().unique()) if "sexo" in df.columns else [])
        if "anio_nac" in df.columns and not df["anio_nac"].dropna().empty:
            anio_min = int(df["anio_nac"].min())
            anio_max = int(df["anio_nac"].max())
            anio_sel = st.slider("Año de nacimiento", anio_min, anio_max, (anio_min, anio_max))
        else:
            anio_sel = None

    df_filtrado = df.copy()
    if sexo_sel and "sexo" in df_filtrado.columns:
        df_filtrado = df_filtrado[df_filtrado["sexo"].isin(sexo_sel)]
    if anio_sel and "anio_nac" in df_filtrado.columns:
        df_filtrado = df_filtrado[(df_filtrado["anio_nac"] >= anio_sel[0]) & (df_filtrado["anio_nac"] <= anio_sel[1])]

    # ------------- Pestañas -------------
    tab1, tab2, tab3, tab4 = st.tabs(["📋 Datos", "📈 Visualizaciones", "🗺️ Mapa (México)", "📤 Exportar"])

######## TABS ########

    # TAB 1
    with tab1:
        st.subheader("🗂️ Vista general de los datos (individuos)")
        st.dataframe(df_filtrado, use_container_width=True)
        c1, c2, c3 = st.columns(3)
        c1.metric("Registros filtrados", len(df_filtrado))
        c2.metric("Municipios únicos", df_filtrado["municipio"].nunique() if "municipio" in df_filtrado.columns else 0)
        c3.metric("Años únicos", df_filtrado["anio_nac"].nunique() if "anio_nac" in df_filtrado.columns else 0)

    # TAB 2
    with tab2:
        st.subheader("📊 Distribución por año de nacimiento")
        if "anio_nac" in df_filtrado.columns and not df_filtrado["anio_nac"].dropna().empty:
            df_anios = df_filtrado["anio_nac"].value_counts().sort_index().reset_index()
            df_anios.columns = ["anio_nac", "cantidad"]
            fig2 = px.bar(df_anios, x="anio_nac", y="cantidad",
                          labels={"anio_nac": "Año de nacimiento", "cantidad": "Cantidad"})
            st.plotly_chart(fig2, use_container_width=True)
        else:
            st.info("La columna 'anio_nac' no existe o no tiene datos.")

        st.subheader("📈 Municipios más frecuentes (top 30)")
        if "municipio" in df_filtrado.columns:
            municipios_top = df_filtrado["municipio"].value_counts().nlargest(30).reset_index()
            municipios_top.columns = ["Municipio", "Cantidad"]
            fig_top = px.bar(municipios_top, x="Municipio", y="Cantidad", color="Municipio", text="Cantidad")
            fig_top.update_traces(textposition="outside")
            fig_top.update_layout(showlegend=False)
            st.plotly_chart(fig_top, use_container_width=True)
        else:
            st.info("La columna 'municipio' no existe en los datos.")

        st.subheader("🍰 Proporción por sexo")
        if "sexo" in df_filtrado.columns:
            sexo_counts = df_filtrado["sexo"].value_counts().reset_index()
            sexo_counts.columns = ["sexo", "cantidad"]
            fig4 = px.pie(sexo_counts, names="sexo", values="cantidad", hole=0.4)
            fig4.update_traces(textposition="inside", textinfo="percent+label")
            st.plotly_chart(fig4, use_container_width=True)
        else:
            st.info("La columna 'sexo' no existe en los datos.")

    # =========================
    # TAB 3: Mapa (MÉXICO)
    # =========================
    with tab3:
        st.subheader("🗺️ Mapa interactivo (México) — múltiples capas y zoom automático")

        SEL = "(Selecciona)"
        ALL = "(TODOS)"

                # ===== NUEVO: prepara resúmenes socioelectorales y necesidades =====
        # PREP
        prep_sec, prep_mun, prep_dl, prep_df, prep_ent = load_prep_pres2024()

        # CONEVAL
        irs_ent_df, irs_mun_df = load_irs_municipios()

        with st.sidebar.expander("📑 Archivos socioelectorales (inspección rápida)", expanded=False):
            st.write("PRES_2024 →", os.path.exists(PATH_PRES2024), PATH_PRES2024)
            if os.path.exists(PATH_PRES2024):
                tmp = _read_table_smart(PATH_PRES2024, nrows=5)
                st.write("Cols PRES (norm):", list(_norm_cols(tmp).columns)[:25])
                st.write("Shape PRES:", tmp.shape)

            st.write("IRS MUN →", os.path.exists(PATH_IRS_MUN), PATH_IRS_MUN)
            if os.path.exists(PATH_IRS_MUN):
                try:
                    xls = pd.ExcelFile(PATH_IRS_MUN)
                    st.write("Hojas IRS_MUN:", xls.sheet_names)
                except Exception as e:
                    st.write("Error Excel IRS_MUN:", e)

            st.write("IRS LOC →", os.path.exists(PATH_IRS_LOC), PATH_IRS_LOC)
            if os.path.exists(PATH_IRS_LOC):
                try:
                    xls = pd.ExcelFile(PATH_IRS_LOC)
                    st.write("Hojas IRS_LOC:", xls.sheet_names)
                except Exception as e:
                    st.write("Error Excel IRS_LOC:", e)

        with st.sidebar.expander("🧪 Diagnóstico rápido (socielectoral)", expanded=True):
            sec, mun, dl, df_, ent = load_prep_pres2024()
            ent_irs, mun_irs = load_irs_municipios()
            loc_irs = load_irs_localidades()

            ok_prep = not (sec.empty and mun.empty and dl.empty and df_.empty and ent.empty)
            ok_irs_m = not mun_irs.empty
            ok_irs_e = not ent_irs.empty
            ok_irs_l = not loc_irs.empty

            st.write("PRES_2024 (ganadores):", "✅" if ok_prep else "❌", 
                    f"secc:{len(sec)} mun:{len(mun)} dl:{len(dl)} df:{len(df_)} ent:{len(ent)}")
            st.write("IRS Municipios:", "✅" if ok_irs_m else "❌", f"filas: {len(mun_irs)}")
            st.write("IRS Entidades:", "✅" if ok_irs_e else "❌", f"filas: {len(ent_irs)}")
            st.write("IRS Localidades:", "✅" if ok_irs_l else "❌", f"filas: {len(loc_irs)}")

            if not ok_prep:
                st.warning("PRES_2024 está vacío. Con el lector nuevo debería llenarse. Si sigue vacío, abre el archivo: si Excel, renómbralo a .xlsx.")

        # ==== Helper nuevo: calcula necesidades ponderadas desde Localidades EN BLOQUE ====
        def _fill_needs_from_localities_bulk(g_polys, estado_nombre=None):
            """
            Rellena PCT_SIN_AGUA / PCT_SIN_DRENAJE / PCT_SIN_ELECTRICIDAD
            ponderando por POB_TOTAL con un solo sjoin para todo el GeoDataFrame.
            - estado_nombre: si viene un estado concreto, usa solo sus localidades.
            """
            if g_polys is None or g_polys.empty or "geometry" not in g_polys.columns:
                return g_polys

            cols = ["PCT_SIN_AGUA", "PCT_SIN_DRENAJE", "PCT_SIN_ELECTRICIDAD"]
            g = g_polys.copy()

            # Fuente de localidades
            if estado_nombre and estado_nombre not in ("(Selecciona)", "(TODOS)"):
                cve = _cod_estado(estado_nombre)
                locs = enriched_localities_for_state(cve)
            else:
                if "CVE_ENT" not in g.columns:
                    return g
                ents = sorted(pd.Series(g["CVE_ENT"]).dropna().astype(str).unique().tolist())
                locs_list = []
                for c in ents:
                    lc = enriched_localities_for_state(c)
                    if lc is not None and not lc.empty:
                        locs_list.append(lc)
                locs = gpd.GeoDataFrame(pd.concat(locs_list, ignore_index=True)) if locs_list else gpd.GeoDataFrame(columns=["geometry"])

            if locs is None or locs.empty or "geometry" not in locs.columns:
                return g

            left = locs.dropna(subset=["geometry"]).copy()
            # Peso: población (fallback=1)
            if "POB_TOTAL" not in left.columns:
                left["POB_TOTAL"] = 1.0
            else:
                left["POB_TOTAL"] = pd.to_numeric(left["POB_TOTAL"], errors="coerce").fillna(1.0)

            keep_left = ["geometry", "POB_TOTAL"] + [c for c in cols if c in left.columns]
            left = left[keep_left]
            if left.empty:
                return g

            # 👇 ID explícito de polígono para no depender de index_right
            right = g[["geometry"]].copy()
            right = right.reset_index(drop=False).rename(columns={"index": "_poly_idx"})
            right = right.set_geometry("geometry")

            # Alinear CRS si hiciera falta
            try:
                if left.crs and right.crs and left.crs != right.crs:
                    left = left.to_crs(right.crs)
            except Exception:
                pass

            try:
                j = gpd.sjoin(left, right, how="inner", predicate="within")
            except Exception:
                return g

            if j.empty:
                return g

            # Por si alguna versión no preserva la columna, intenta rescate
            if "_poly_idx" not in j.columns:
                if "index_right" in j.columns:
                    j["_poly_idx"] = j["index_right"]
                else:
                    st.warning("No se pudo identificar el ID de polígono tras sjoin.")
                    return g

            def _wm(d, col):
                if col not in d.columns:
                    return None
                v = pd.to_numeric(d[col], errors="coerce")
                w = pd.to_numeric(d["POB_TOTAL"], errors="coerce").fillna(1.0)
                s, ws = (v * w).sum(), w.sum()
                return float(s / ws) if ws and v.notna().any() else None

            agg = j.groupby("_poly_idx").apply(lambda d: pd.Series({
                "PCT_SIN_AGUA": _wm(d, "PCT_SIN_AGUA"),
                "PCT_SIN_DRENAJE": _wm(d, "PCT_SIN_DRENAJE"),
                "PCT_SIN_ELECTRICIDAD": _wm(d, "PCT_SIN_ELECTRICIDAD"),
            })).round(2)

            # join por índice (los _poly_idx corresponden al índice de g)
            g = g.join(agg)
            return g

        # Helper: adjunta ganador y necesidades a un GeoDataFrame por nivel
        def _attach_winner_and_needs(gdf, level: str):
            """
            Adjunta:
            - Ganador 2024 y margen (PRES_2024)
            - % necesidades (IRS) con fallback DESDE Localidades en bloque
            - NECESIDAD_1/2/3 y NECESIDAD_TOP_* (ranking)
            """
            if gdf is None or gdf.empty:
                return gdf

            g = gdf.copy()
            SEL = "(Selecciona)"
            ALL = "(TODOS)"

            def _has_needs(df):
                cols = ["PCT_SIN_AGUA", "PCT_SIN_DRENAJE", "PCT_SIN_ELECTRICIDAD"]
                return any((c in df.columns) and df[c].notna().any() for c in cols)

            # ===== ENTIDAD =====
            if level == "estado":
                c_ent = pick_first_existing_column(g, ["CODIGO_ENT", "CVE_ENT", "ENTIDAD", "CVE_ENTI"])
                if not c_ent:
                    return g
                g["CVE_ENT"] = g[c_ent].apply(lambda x: _z(x, 2))

                # Ganador
                if "prep_ent" in globals() and not prep_ent.empty:
                    g = g.merge(
                        prep_ent[["CVE_ENT", "GANADOR_2024", "MARGEN_PP_2024", "VOTOS_VALIDOS_2024"]],
                        on="CVE_ENT", how="left"
                    )

                # IRS directo por estado, o ponderado desde municipios
                if "irs_ent_df" in globals() and not irs_ent_df.empty and "CVE_ENT" in irs_ent_df.columns and "CVE_MUN" not in irs_ent_df.columns:
                    g = g.merge(
                        irs_ent_df[["CVE_ENT", "PCT_SIN_AGUA", "PCT_SIN_DRENAJE", "PCT_SIN_ELECTRICIDAD", "IRS_2020", "IRS_GRADO_2020"]],
                        on="CVE_ENT", how="left"
                    )
                elif "irs_mun_df" in globals() and not irs_mun_df.empty:
                    tmp = irs_mun_df.copy()
                    if "POB_2020" not in tmp.columns:
                        tmp["POB_2020"] = 1.0
                    cols = ["PCT_SIN_AGUA", "PCT_SIN_DRENAJE", "PCT_SIN_ELECTRICIDAD"]
                    tmp = tmp.dropna(subset=["CVE_ENT"])
                    ent_stats = tmp.groupby("CVE_ENT").apply(
                        lambda d: pd.Series(_weighted_means(d, "POB_2020", cols))
                    ).reset_index()
                    ent_stats = ent_stats.merge(
                        tmp.groupby("CVE_ENT", as_index=False)[["IRS_2020"]].mean(),
                        on="CVE_ENT", how="left"
                    )
                    g = g.merge(ent_stats, on="CVE_ENT", how="left")

                # Fallback FINAL: calcula desde Localidades (incluye (TODOS))
                if not _has_needs(g):
                    g = _fill_needs_from_localities_bulk(g, st.session_state.get("mx_estado"))

                return _add_need_rankings(g)

            # ===== MUNICIPIO =====
            if level == "municipio":
                c_ent = pick_first_existing_column(g, ["CVE_ENT", "ENTIDAD", "CVE_ENTI", "CODIGO_ENT"])
                c_mun = pick_first_existing_column(g, ["CVE_MUN", "MUNICIPIO", "MUN", "CVE_MPIO"])
                if not (c_ent and c_mun):
                    return g
                g["CVE_ENT"] = g[c_ent].apply(lambda x: _z(x, 2))
                g["CVE_MUN"] = g[c_mun].apply(lambda x: _z(x, 3))

                if "prep_mun" in globals() and not prep_mun.empty:
                    g = g.merge(
                        prep_mun[["CVE_ENT", "CVE_MUN", "GANADOR_2024", "MARGEN_PP_2024"]],
                        on=["CVE_ENT", "CVE_MUN"], how="left"
                    )
                if "irs_mun_df" in globals() and not irs_mun_df.empty:
                    g = g.merge(
                        irs_mun_df[["CVE_ENT", "CVE_MUN", "PCT_SIN_AGUA", "PCT_SIN_DRENAJE",
                                    "PCT_SIN_ELECTRICIDAD", "IRS_2020", "IRS_GRADO_2020"]],
                        on=["CVE_ENT", "CVE_MUN"], how="left"
                    )

                # Fallback desde Localidades (bloque)
                if not _has_needs(g):
                    g = _fill_needs_from_localities_bulk(g, st.session_state.get("mx_estado"))

                return _add_need_rankings(g)

            # ===== DISTRITO LOCAL =====
            if level == "dl":
                c_ent = pick_first_existing_column(g, ["CVE_ENT", "ENTIDAD", "CVE_ENTI", "CODIGO_ENT"])
                c_dl  = pick_first_existing_column(g, ["DISTRITO_L", "DIST_LOC", "CVE_DIST", "DL"])
                if not (c_ent and c_dl):
                    return g
                g["CVE_ENT"] = g[c_ent].apply(lambda x: _z(x, 2))
                try:
                    g["DL"] = g[c_dl].astype(int)
                except Exception:
                    g["DL"] = g[c_dl]

                if "prep_dl" in globals() and not prep_dl.empty:
                    g = g.merge(
                        prep_dl[["CVE_ENT", "DL", "GANADOR_2024", "MARGEN_PP_2024"]],
                        on=["CVE_ENT", "DL"], how="left"
                    )

                # Necesidades desde Localidades (bloque)
                g = _fill_needs_from_localities_bulk(g, st.session_state.get("mx_estado"))

                return _add_need_rankings(g)

            # ===== DISTRITO FEDERAL =====
            if level == "df":
                c_ent = pick_first_existing_column(g, ["CVE_ENT", "ENTIDAD", "CVE_ENTI", "CODIGO_ENT"])
                c_df  = pick_first_existing_column(g, ["DISTRITO_F", "DIST_FED", "CVE_DIST", "DF"])
                if not (c_ent and c_df):
                    return g
                g["CVE_ENT"] = g[c_ent].apply(lambda x: _z(x, 2))
                try:
                    g["DF"] = g[c_df].astype(int)
                except Exception:
                    g["DF"] = g[c_df]

                if "prep_df" in globals() and not prep_df.empty:
                    g = g.merge(
                        prep_df[["CVE_ENT", "DF", "GANADOR_2024", "MARGEN_PP_2024"]],
                        on=["CVE_ENT", "DF"], how="left"
                    )

                # Necesidades desde Localidades (bloque)
                g = _fill_needs_from_localities_bulk(g, st.session_state.get("mx_estado"))

                return _add_need_rankings(g)

            # ===== SECCIÓN =====
            if level == "seccion":
                c_ent = pick_first_existing_column(g, ["CVE_ENT", "ENTIDAD", "CVE_ENTI", "CODIGO_ENT"])
                c_sec = pick_first_existing_column(g, ["SECCION", "SECC", "CVE_SECC"])
                if not (c_ent and c_sec):
                    return g
                g["CVE_ENT"] = g[c_ent].apply(lambda x: _z(x, 2))
                g["SECCION"] = g[c_sec].astype(int)

                if "prep_sec" in globals() and not prep_sec.empty:
                    g = g.merge(
                        prep_sec[["CVE_ENT", "SECCION", "GANADOR_2024", "MARGEN_PP_2024"]],
                        on=["CVE_ENT", "SECCION"], how="left"
                    )

                # Necesidades desde Localidades (bloque)
                g = _fill_needs_from_localities_bulk(g, st.session_state.get("mx_estado"))

                return _add_need_rankings(g)

            return g


        # ---- Selectores (SOLO una vez, y dentro del with tab3)
        estados_opts = lista_estados()
        cA, cB, cC = st.columns([1.2, 1, 1])
        with cA:
            estado_sel = st.selectbox("Estado", [SEL, ALL] + estados_opts, index=0, key="mx_estado")
        with cB:
            show_labels = st.checkbox("Etiquetas en polígonos", value=False, key="mx_labels")
            show_individuos = st.checkbox("Individuos", value=False, key="mx_indvs")
        with cC:
            simplify_polys = st.checkbox("Simplificar polígonos", value=False, key="mx_simpl")
            simp_tol = st.number_input(
                "Tolerancia simplificación",
                0.0005, 0.01, 0.001, step=0.0005, format="%.4f", key="mx_simpl_tol"
            )

        # Opciones dependientes del estado
        if estado_sel not in (SEL, ALL):
            muni_opts = [ALL] + lista_municipios(estado_sel)
            dl_opts   = [ALL] + [str(x) for x in lista_dl(estado_sel)]
            df_opts   = [ALL] + [str(x) for x in lista_df(estado_sel)]
        else:
            muni_opts, dl_opts, df_opts = [], [], []

        # Selects de municipio / distritos
        c1, c2, c3 = st.columns(3)
        with c1:
            municipio_sel = st.selectbox("Municipio (opcional)", [SEL] + muni_opts, index=0, key="mx_mun")
        with c2:
            dl_sel = st.selectbox("Distrito Local (opcional)", [SEL] + dl_opts, index=0, key="mx_dl")
        with c3:
            df_sel = st.selectbox("Distrito Federal (opcional)", [SEL] + df_opts, index=0, key="mx_df")

        # Secciones (ya con los filtros anteriores)
        if estado_sel not in (SEL, ALL):
            sec_opts = [ALL] + [str(x) for x in lista_secciones(
                estado_nombre   = estado_sel,
                municipio_nombre= municipio_sel if municipio_sel not in (SEL, ALL) else None,
                dl_sel          = dl_sel        if dl_sel        not in (SEL, ALL) else None,
                df_sel          = df_sel        if df_sel        not in (SEL, ALL) else None,
            )]
        else:
            sec_opts = []

        seccion_sel = st.selectbox(
            "Sección electoral (opcional)",
            [SEL] + sec_opts, index=0, key="mx_seccion"
        )

        # Localidades (con filtros Mpio/DL/DF)
        if estado_sel not in (SEL, ALL):
            loc_opts = [ALL] + lista_localidades(
                estado_nombre   = estado_sel,
                municipio_nombre= municipio_sel if municipio_sel not in (SEL, ALL) else None,
                dl_sel          = dl_sel        if dl_sel        not in (SEL, ALL) else None,
                df_sel          = df_sel        if df_sel        not in (SEL, ALL) else None,
            )
            localidad_sel = st.selectbox("Localidad (opcional)", [SEL] + loc_opts, index=0, key="mx_loc_sel")
        else:
            localidad_sel = SEL

        # ====== Mapa base (sin wrap infinito) ======
        m = leafmap.Map(center=[23.6345, -102.5528], zoom=5, draw_control=False, measure_control=False, tiles=None)
        folium.TileLayer(
            tiles="https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png",
            name="OpenStreetMap",
            attr="© OpenStreetMap contributors",
            control=False,
            no_wrap=True,
            max_zoom=19
        ).add_to(m)

        # ---- Helpers locales del mapa
        def load_and_filter_layer(
            path, ent_code, ent_candidates, label_candidates,
            filter_candidates=None, filter_value=None, lname=""
        ):
            g = load_gdf(path, ["Polygon","MultiPolygon"], layer_name=lname)
            if g is None or g.empty:
                return None, None
            if ent_code is not None:
                col_ent = pick_first_existing_column(g, ent_candidates)
                if col_ent is None:
                    return None, None
                g = g[g[col_ent] == ent_code].copy()
                if g.empty:
                    return None, None

            # Subfiltro por columna (cuando corresponde)
            if filter_candidates and filter_value and filter_value not in (SEL, ALL):
                col_f = pick_first_existing_column(g, filter_candidates)
                if col_f:
                    try:
                        val = int(filter_value)
                    except Exception:
                        val = filter_value
                    g = g[g[col_f] == val]

            if g.empty:
                return None, None

            if simplify_polys:
                try:
                    g["geometry"] = g.geometry.simplify(simp_tol, preserve_topology=True)
                except Exception:
                    pass

            g = _make_valid(g)
            lab = pick_first_existing_column(g, label_candidates) or "id"
            return g, lab

        def remember_focus(name_key, current_value, gdf_to_zoom):
            prev_key = f"prev_{name_key}"
            prev_val = st.session_state.get(prev_key, None)
            changed = (current_value != prev_val) and (current_value not in (None, SEL))
            st.session_state[prev_key] = current_value

            if gdf_to_zoom is None or gdf_to_zoom.empty:
                return False

            b = bounds_from_gdf(gdf_to_zoom)
            if b:
                st.session_state["last_focus"] = name_key
                st.session_state["last_bounds"] = b
            return changed

        # ---- Dibujo y zoom
        ge = gdf_entidades()
        g_estado_sel = None
        cod = None

        if estado_sel == ALL:
            if ge is not None and not ge.empty:
                ge_ext = _attach_winner_and_needs(ge, "estado")
                add_polygons_with_hover_multi(
                    m, ge_ext, "Estados",
                    [("NOMBRE_ESTADO","Estado"),
                    ("GANADOR_2024","Ganador 2024"),
                    ("MARGEN_PP_2024","Margen p.p."),
                    ("VOTOS_VALIDOS_2024","Votos válidos"),
                    ("NECESIDAD_1","1ª necesidad"),
                    ("NECESIDAD_2","2ª"),
                    ("NECESIDAD_3","3ª"),
                    ("IRS_2020","IRS 2020"),
                    ("IRS_GRADO_2020","Grado IRS")],
                    style={"fillColor":"#84d18a","fillOpacity":0.20,"color":"#256b2a","weight":1.5},
                    highlight=True
                )

                # Para que el zoom funcione cuando eliges (TODOS)
                g_estado_sel = ge

        elif estado_sel not in (SEL, ALL):
            if ge is not None and not ge.empty:
                g_estado_sel = ge[ge["NOMBRE_ESTADO"] == estado_sel]
                if not g_estado_sel.empty:
                    g_estado_sel_ext = _attach_winner_and_needs(g_estado_sel, "estado")
                    add_polygons_with_hover_multi(
                        m, g_estado_sel_ext, "Estado",
                        [("NOMBRE_ESTADO","Estado"),
                        ("GANADOR_2024","Ganador 2024"),
                        ("MARGEN_PP_2024","Margen p.p."),
                        ("VOTOS_VALIDOS_2024","Votos válidos"),
                        ("NECESIDAD_1","1ª necesidad"),
                        ("NECESIDAD_2","2ª"),
                        ("NECESIDAD_3","3ª"),
                        ("IRS_2020","IRS 2020"),
                        ("IRS_GRADO_2020","Grado IRS")],
                        style={"fillColor":"#74c476","fillOpacity":0.28,"color":"#256b2a","weight":2},
                        highlight=True
                    )

                    cod = _cod_estado(estado_sel)

        # Municipio
        g_mun_sel, lab_mun = (None, None)
        if estado_sel not in (SEL, ALL) and municipio_sel != SEL:
            g_mun_sel, lab_mun = load_and_filter_layer(
                PATH_MUN, cod,
                ["ENTIDAD","CVE_ENT","CVE_ENTI","CVEGEO","CVEGEO_ENT"],
                ["NOM_MUN","NOMBRE","MUNICIPIO","NOM_MPIO"],
                ["NOM_MUN","NOMBRE","MUNICIPIO","NOM_MPIO"],
                municipio_sel, "Municipios"
            )
        if g_mun_sel is not None and not g_mun_sel.empty:
            g_mun_sel_ext = _attach_winner_and_needs(g_mun_sel, "municipio")
            add_polygons_with_hover_multi(
                m, g_mun_sel_ext, "Municipio",
                [(lab_mun, "Municipio"),
                ("GANADOR_2024","Ganador 2024"),
                ("MARGEN_PP_2024","Margen p.p."),
                ("VOTOS_VALIDOS_2024","Votos válidos"),
                ("NECESIDAD_1","1ª necesidad"),
                ("NECESIDAD_2","2ª"),
                ("NECESIDAD_3","3ª"),
                ("IRS_2020","IRS 2020"),
                ("IRS_GRADO_2020","Grado IRS")],
                style={"fillColor":"#6baed6","fillOpacity":0.45,"color":"blue","weight":2},
                highlight=True
            )
            if show_labels:
                add_polygon_centroid_labels(m, g_mun_sel, lab_mun, "Etiquetas Municipio", font_size="12px")


        # Distrito Local
        g_dl_sel, lab_dl = (None, None)
        if estado_sel not in (SEL, ALL) and dl_sel != SEL:
            g_dl_sel, lab_dl = load_and_filter_layer(
                PATH_DL, cod,
                ["ENTIDAD","CVE_ENT","CVE_ENTI","CVEGEO","CVEGEO_ENT"],
                ["DISTRITO_L","DIST_LOC","CVE_DIST","NOM_DIST"],
                ["DISTRITO_L","DIST_LOC","CVE_DIST","NOM_DIST"],
                dl_sel, "Distritos Locales"
            )
            if g_dl_sel is not None and not g_dl_sel.empty:
                g_dl_sel_ext = _attach_winner_and_needs(g_dl_sel, "dl")
                add_polygons_with_hover_multi(
                    m, g_dl_sel_ext, "Distrito Local",
                    [(lab_dl, "DL"),
                    ("GANADOR_2024","Ganador 2024"),
                    ("MARGEN_PP_2024","Margen p.p."),
                    ("VOTOS_VALIDOS_2024","Votos válidos"),
                    ("NECESIDAD_1","1ª necesidad"),
                    ("NECESIDAD_2","2ª"),
                    ("NECESIDAD_3","3ª")],
                    style={"fillColor":"#ff7f7f","fillOpacity":0.35,"color":"#c0392b","weight":2},
                    highlight=True
                )

        # Distrito Federal  ❗Faltaba cargarlo
        g_df_sel, lab_df = (None, None)
        if estado_sel not in (SEL, ALL) and df_sel != SEL:
            g_df_sel, lab_df = load_and_filter_layer(
                PATH_DF, cod,
                ["ENTIDAD","CVE_ENT","CVE_ENTI","CVEGEO","CVEGEO_ENT"],
                ["DISTRITO_F","DIST_FED","CVE_DIST","NOM_DIST"],
                ["DISTRITO_F","DIST_FED","CVE_DIST","NOM_DIST"],
                df_sel, "Distritos Federales"
            )
        if g_df_sel is not None and not g_df_sel.empty:
            g_df_sel_ext = _attach_winner_and_needs(g_df_sel, "df")
            add_polygons_with_hover_multi(
                m, g_df_sel_ext, "Distrito Federal",
                [(lab_df, "DF"),
                ("GANADOR_2024","Ganador 2024"),
                ("MARGEN_PP_2024","Margen p.p."),
                ("VOTOS_VALIDOS_2024","Votos válidos"),
                ("NECESIDAD_1","1ª necesidad"),
                ("NECESIDAD_2","2ª"),
                ("NECESIDAD_3","3ª")],
                style={"fillColor":"#ff7f7f","fillOpacity":0.35,"color":"#c0392b","weight":2},
                highlight=True
            )

        # Secciones (todas las filtradas por Mpio/DL/DF si elige (TODOS))
        if estado_sel not in (SEL, ALL) and seccion_sel == ALL:
            muni_f = municipio_sel if municipio_sel not in (SEL, ALL) else None
            dl_f   = dl_sel        if dl_sel        not in (SEL, ALL) else None
            df_f   = df_sel        if df_sel        not in (SEL, ALL) else None

            gs = load_gdf(PATH_SEC, ["Polygon","MultiPolygon"], layer_name="Secciones")
            if gs is not None and not gs.empty:
                col_ent = pick_first_existing_column(gs, ["ENTIDAD","CVE_ENT","CVE_ENTI"])
                if col_ent:
                    gs = gs[gs[col_ent]==_cod_estado(estado_sel)].copy()

                if muni_f:
                    gm = load_gdf(PATH_MUN, ["Polygon","MultiPolygon"], layer_name="Municipios")
                    if gm is not None and not gm.empty:
                        c_ent = pick_first_existing_column(gm, ["ENTIDAD","CVE_ENT","CVE_ENTI"])
                        c_nom = pick_first_existing_column(gm, ["NOM_MUN","NOMBRE","MUNICIPIO","NOM_MPIO"])
                        if c_ent and c_nom:
                            gm_sel = gm[(gm[c_ent]==_cod_estado(estado_sel)) & (gm[c_nom]==muni_f)]
                            if not gm_sel.empty:
                                gs = gpd.sjoin(gs, gm_sel[["geometry"]], predicate="intersects", how="inner") \
                                    .drop(columns=["index_right"], errors="ignore")

                if dl_f:
                    gd = load_gdf(PATH_DL, ["Polygon","MultiPolygon"], layer_name="Distritos Locales")
                    if gd is not None and not gd.empty:
                        c_ent = pick_first_existing_column(gd, ["ENTIDAD","CVE_ENT","CVE_ENTI","CVEGEO","CVEGEO_ENT"])
                        c_d   = pick_first_existing_column(gd, ["DISTRITO_L","DIST_LOC","CVE_DIST"])
                        if c_ent and c_d:
                            try: v = int(dl_f)
                            except: v = dl_f
                            gd_sel = gd[(gd[c_ent]==_cod_estado(estado_sel)) & (gd[c_d]==v)]
                            if not gd_sel.empty:
                                gs = gpd.sjoin(gs, gd_sel[["geometry"]], predicate="intersects", how="inner") \
                                    .drop(columns=["index_right"], errors="ignore")

                if df_f:
                    gf = load_gdf(PATH_DF, ["Polygon","MultiPolygon"], layer_name="Distritos Federales")
                    if gf is not None and not gf.empty:
                        c_ent = pick_first_existing_column(gf, ["ENTIDAD","CVE_ENT","CVE_ENTI","CVEGEO","CVEGEO_ENT"])
                        c_d   = pick_first_existing_column(gf, ["DISTRITO_F","DIST_FED","CVE_DIST"])
                        if c_ent and c_d:
                            try: v = int(df_f)
                            except: v = df_f
                            gf_sel = gf[(gf[c_ent]==_cod_estado(estado_sel)) & (gf[c_d]==v)]
                            if not gf_sel.empty:
                                gs = gpd.sjoin(gs, gf_sel[["geometry"]], predicate="intersects", how="inner") \
                                    .drop(columns=["index_right"], errors="ignore")

                if gs is not None and not gs.empty:
                    gs_ext = _attach_winner_and_needs(gs, "seccion")
                    lab = pick_first_existing_column(gs_ext, ["SECCION","SECC","CVE_SECC"]) or "id"
                    add_polygons_with_hover_multi(
                        m, gs_ext, "Secciones (filtradas)",
                        [(lab, "Sección"),
                        ("GANADOR_2024","Ganador 2024"),
                        ("MARGEN_PP_2024","Margen p.p."),
                        ("VOTOS_VALIDOS_2024","Votos válidos"),
                        ("NECESIDAD_1","1ª necesidad"),
                        ("NECESIDAD_2","2ª"),
                        ("NECESIDAD_3","3ª")],
                        style={"fillColor":"#b19cd9","fillOpacity":0.25,"color":"#6f42c1","weight":1},
                        highlight=True
                    )

        # Sección específica
        g_sec_sel, lab_sec = (None, None)
        if estado_sel not in (SEL, ALL) and seccion_sel not in (SEL, ALL):
            g_sec_sel, lab_sec = load_and_filter_layer(
                PATH_SEC, cod,
                ["ENTIDAD","CVE_ENT","CVE_ENTI","CVEGEO","CVEGEO_ENT"],
                ["SECCION","SECC","CVE_SECC"],
                ["SECCION","SECC","CVE_SECC"],
                seccion_sel, "Secciones"
            )

            if g_sec_sel is not None and not g_sec_sel.empty:
                g_sec_sel_ext = _attach_winner_and_needs(g_sec_sel, "seccion")
                add_polygons_with_hover_multi(
                    m, g_sec_sel_ext, "Sección",
                    [(lab_sec, "Sección"),
                    ("GANADOR_2024","Ganador 2024"),
                    ("MARGEN_PP_2024","Margen p.p."),
                    ("VOTOS_VALIDOS_2024","Votos válidos"),
                    ("NECESIDAD_1","1ª necesidad"),
                    ("NECESIDAD_2","2ª"),
                    ("NECESIDAD_3","3ª")],
                    style={"fillColor":"#9b59b6","fillOpacity":0.50,"color":"#6f42c1","weight":2},
                    highlight=True
                )

                if show_labels:
                    add_polygon_centroid_labels(m, g_sec_sel, lab_sec, "Etiquetas Sección", font_size="11px")

        # Puntos (Individuos)
        if show_individuos:
            add_points_cluster_from_df(
                m, df_filtrado,
                lat_col="y", lon_col="x",
                popup_cols=("nombre_completo","municipio","sexo","anio_nac","colonia"),
                layer_name="Individuos",
                color="black",
                max_points=40000
            )

        # Localidades (puntos) con filtros Mpio / DL / DF
        g_loc = None
        if estado_sel not in (SEL, ALL) and localidad_sel != SEL:
            base_loc = localidades_por_estado_municipio(
                estado_sel,
                municipio_nombre = municipio_sel if municipio_sel not in (SEL, ALL) else None,
                dl_sel           = dl_sel if dl_sel not in (SEL, ALL) else None,
                df_sel           = df_sel if df_sel not in (SEL, ALL) else None,
                max_points       = 80000
            )

            if base_loc is not None and not base_loc.empty:
                if localidad_sel == ALL:
                    g_loc = base_loc
                else:
                    base_loc["__NOM_LOC_NORM__"] = base_loc.get("NOM_LOC","").astype(str).map(_norm_name)
                    g_loc = base_loc[ base_loc["__NOM_LOC_NORM__"] == _norm_name(localidad_sel) ].copy()


            # Merge con IRS por localidad (a prueba de columnas faltantes)
            irs_loc = load_irs_localidades()
            if not irs_loc.empty and g_loc is not None and not g_loc.empty:
                c_ent = pick_first_existing_column(g_loc, ["CVE_ENT","ENTIDAD","CVE_ENTI"])
                c_mun = pick_first_existing_column(g_loc, ["CVE_MUN","MUN","CVE_MPIO"])
                c_loc = pick_first_existing_column(g_loc, ["CVE_LOC","LOC","CVE_LOCL"])
                if c_ent and c_mun and c_loc:
                    g_loc["CVE_ENT"] = g_loc[c_ent].apply(lambda x: _z(x,2))
                    g_loc["CVE_MUN"] = g_loc[c_mun].apply(lambda x: _z(x,3))
                    g_loc["CVE_LOC"] = g_loc[c_loc].apply(lambda x: _z(x,4))

                    keys = ["CVE_ENT","CVE_MUN","CVE_LOC"]
                    value_cols = ["PCT_SIN_AGUA","PCT_SIN_DRENAJE","PCT_SIN_ELECTRICIDAD","IRS_2020","IRS_GRADO_2020"]

                    # crea faltantes si no vinieron en IRS
                    for c in value_cols:
                        if c not in irs_loc.columns:
                            irs_loc[c] = pd.NA

                    g_loc = g_loc.merge(irs_loc[keys + value_cols], on=keys, how="left")


            # Ganador de la sección que contiene la localidad (sólo con las mostradas)
            gsec = load_gdf(PATH_SEC, ["Polygon","MultiPolygon"], layer_name="Secciones")
            if gsec is not None and not gsec.empty and g_loc is not None and not g_loc.empty and not prep_sec.empty:
                c_ent_s = pick_first_existing_column(gsec, ["CVE_ENT","ENTIDAD","CVE_ENTI"])
                c_sec_s = pick_first_existing_column(gsec, ["SECCION","SECC","CVE_SECC"])
                gsec_w = gsec[[c_ent_s, c_sec_s, "geometry"]].copy()
                gsec_w = gsec_w.rename(columns={c_ent_s:"CVE_ENT", c_sec_s:"SECCION"})
                gsec_w["CVE_ENT"] = gsec_w["CVE_ENT"].apply(lambda x: _z(x,2))
                gsec_w["SECCION"] = gsec_w["SECCION"].astype(int)
                gsec_w = gsec_w.merge(prep_sec[["CVE_ENT","SECCION","GANADOR_2024","MARGEN_PP_2024"]], on=["CVE_ENT","SECCION"], how="left")
                try:
                    # sjoin punto en polígono (rápido sobre el subconjunto)
                    join = gpd.sjoin(
                        g_loc.dropna(subset=["geometry"]).set_geometry("geometry"),
                        gsec_w.set_geometry("geometry"),
                        how="left", predicate="within"
                    )
                    g_loc = g_loc.join(join[["GANADOR_2024","MARGEN_PP_2024"]])
                except Exception:
                    pass

            # Limpieza de texto y tipado (¡sin rearmar g_loc!)
            if g_loc is not None and not g_loc.empty:
                for c in ["NOM_LOC", "AMBITO", "NOM_MUN", "NOM_ENT"]:
                    if c in g_loc.columns:
                        g_loc[c] = g_loc[c].map(clean_text)
                if "POB_TOTAL" in g_loc.columns:
                    g_loc["POB_TOTAL"] = pd.to_numeric(g_loc["POB_TOTAL"], errors="coerce")
                if "VIVIENDAS_HAB" in g_loc.columns:
                    g_loc["VIVIENDAS_HAB"] = pd.to_numeric(g_loc["VIVIENDAS_HAB"], errors="coerce")

                cluster = MarkerCluster(name="Localidades", show=True)
                cluster.add_to(m)

            for _, r in g_loc.iterrows():
                    try:
                        nom_loc = safe_str(r.get("NOM_LOC", "(s/n)"))
                        ambito  = safe_str(r.get("AMBITO", ""))
                        nom_mun = safe_str(r.get("NOM_MUN", ""))
                        nom_ent = safe_str(r.get("NOM_ENT", ""))

                        pob = r.get("POB_TOTAL", "")
                        viv = r.get("VIVIENDAS_HAB", "")
                        pob = "" if pd.isna(pob) else f"{int(pob):,}".replace(",", " ")
                        viv = "" if pd.isna(viv) else f"{int(viv):,}".replace(",", " ")

                        # ganador de su sección (si lo pudimos anexar)
                        ganador = safe_str(r.get("GANADOR_2024", ""))
                        margen  = r.get("MARGEN_PP_2024", None)
                        margen_txt = "" if (margen is None or pd.isna(margen)) else f"{margen}%"

                        # ranking de necesidades para ESTA localidad (si tiene los %)
                        row_needs = _rank_needs_row(r)
                        n1, n2, n3 = row_needs["NECESIDAD_1"], row_needs["NECESIDAD_2"], row_needs["NECESIDAD_3"]

                        popup_html = f"""
                        <div style='font-size:12px'>
                        <b>{nom_loc}</b><br>
                        {nom_mun}, {nom_ent}<br>
                        Ámbito: {ambito}<br>
                        Población: {pob} &nbsp;|&nbsp; Viviendas: {viv}<br>
                        <hr style="margin:4px 0;">
                        <b>Ganador 2024:</b> {ganador} {("("+margen_txt+")" if margen_txt else "")}<br>
                        <b>Necesidades:</b><br>
                        • {n1}<br>
                        • {n2}<br>
                        • {n3}
                        </div>
                        """.strip()

                        tooltip_html = f"""<div>
                        <b>{nom_loc}</b><br>
                        {("Ganó: " + ganador) if ganador else ""}{(" — margen " + margen_txt) if margen_txt else ""}<br>
                        {("1ª: " + n1) if n1 else ""}{("<br>2ª: " + n2) if n2 else ""}{("<br>3ª: " + n3) if n3 else ""}
                        </div>"""

                        y = float(r.geometry.y)
                        x = float(r.geometry.x)
                        folium.CircleMarker(
                            location=[y, x],
                            radius=2.8,
                            color="#111",
                            fill=True,
                            fill_opacity=0.85,
                            popup=folium.Popup(popup_html, max_width=280),
                            tooltip=folium.Tooltip(tooltip_html, sticky=True, direction="top")
                        ).add_to(cluster)
                    except Exception:
                        continue

            else:
                st.info("No se encontraron localidades con ese filtro.")
        elif localidad_sel != SEL and estado_sel == ALL:
            st.warning("Para mostrar localidades, elige un Estado distinto de (TODOS).")

        # ---- ZOOM pegajoso
        changed = False
        if estado_sel == ALL:
            changed = remember_focus("estado", estado_sel, g_estado_sel)
        elif estado_sel not in (SEL, ALL):
            changed = remember_focus("estado", estado_sel, g_estado_sel)

        changed = remember_focus("municipio", municipio_sel, g_mun_sel) or changed
        changed = remember_focus("dl",        dl_sel,        g_dl_sel)  or changed
        changed = remember_focus("df",        df_sel,        g_df_sel)  or changed
        changed = remember_focus("seccion",   seccion_sel,   g_sec_sel) or changed
        changed = remember_focus("localidad", localidad_sel, g_loc)     or changed

        last_bounds = st.session_state.get("last_bounds")
        if last_bounds:
            try:
                m.fit_bounds(last_bounds)
            except Exception:
                pass

        # Control de capas y render con fallback
        folium.LayerControl(collapsed=False).add_to(m)
        try:
            m.to_streamlit(height=680)
        except Exception:
            st.warning("⚠️ Detecté caracteres especiales en el HTML del mapa. Uso modo alterno.")
            html_str = m.get_root().render()
            if isinstance(html_str, bytes):
                html_str = html_str.decode("utf-8", "ignore")
            st_html(html_str, height=680)

    # TAB 4: Exportar
    with tab4:
        st.subheader("📁 Exportar datos filtrados (individuos)")
        nombre_archivo = f"datos_filtrados_{datetime.now().strftime('%Y%m%d_%H%M%S')}.csv"
        st.download_button(
            label="⬇️ Descargar CSV",
            data=df_filtrado.to_csv(index=False).encode("utf-8"),
            file_name=nombre_archivo,
            mime="text/csv"
        )