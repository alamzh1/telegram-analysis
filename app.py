"""Веб-интерфейс Telegram-аналитика (Streamlit).

Запуск:
    streamlit run app.py

Откроется страница в браузере (http://localhost:8501). Всё считается
локально: файл экспорта никуда не отправляется. Единственное обращение
в интернет — разовая загрузка модели тональности с huggingface.co.
"""

import hashlib
import io
import zipfile
from pathlib import Path

import pandas as pd
import plotly.express as px
import streamlit as st

from tg_analysis import authorship, interaction, sentiment, timeline
from tg_analysis.compare import baseline_overlap, tfidf_similarity, tfidf_top, top_lemmas
from tg_analysis.load import chat_titles, list_chats, messages_to_frame, read_export
from tg_analysis.stats import author_stats, top_emoji

DEFAULT_PATH = Path("data/result.json")

# Категориальная палитра: цвет закреплён за автором (по порядку активности),
# а не за местом на конкретном графике. Восьмой и дальше — «Другие» (серый).
PALETTE = ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17", "#6a4ce2"]
OTHER = "Другие"
OTHER_COLOR = "#9c9c9c"
SEQUENTIAL = ["#cce3fd", "#84b9f3", "#338ced", "#1b64be", "#0e3d7e"]
DIVERGING = ["#ec4647", "#efefef", "#257de0"]  # негатив ← нейтрально → позитив
SINGLE = PALETTE[0]

VARIANTS = {"С именами собственными": "lemmas", "Без имён собственных": "lemmas_no_names"}

st.set_page_config(page_title="Telegram-аналитик", page_icon="💬", layout="wide")


# ---------------------------------------------------------------------------
# Загрузка и кэширование
# ---------------------------------------------------------------------------
# cache_resource — объект хранится один (без копий): экспорт может весить сотни МБ.
@st.cache_resource(show_spinner="Читаю экспорт…", max_entries=2)
def get_export(key: str, _raw: bytes | None, path: str | None) -> dict:
    """key — хэш содержимого; аргументы с «_» Streamlit не хэширует."""
    return read_export(_raw if _raw is not None else path)


@st.cache_data(show_spinner="Готовлю таблицу сообщений…")
def get_chat(key: str, chat_idx: int, _export: dict) -> pd.DataFrame:
    return messages_to_frame(list_chats(_export)[chat_idx].get("messages", []))


@st.cache_data(show_spinner="Лемматизация и поиск имён (Natasha)…")
def get_lemmas(key: str, chat_idx: int, _df: pd.DataFrame) -> pd.DataFrame:
    from tg_analysis.nlp import add_lemmas

    return add_lemmas(_df)


@st.cache_data(show_spinner="Определяю тональность (первый раз скачивается модель ~45 МБ)…")
def get_sentiment(key: str, chat_idx: int, _df: pd.DataFrame) -> pd.DataFrame:
    return sentiment.add_sentiment(_df)


@st.cache_resource(show_spinner="Обучаю модель определения автора…", max_entries=4)
def get_authorship(key: str, chat_idx: int, min_messages: int, max_authors: int,
                   _df: pd.DataFrame) -> dict | None:
    return authorship.evaluate(_df, min_messages=min_messages, max_authors=max_authors)


def color_map(authors_by_activity: list[str]) -> dict[str, str]:
    """Автор → цвет. Первые 7 по активности получают свой цвет, остальные — серый."""
    cmap = {a: PALETTE[i] for i, a in enumerate(authors_by_activity[:len(PALETTE)])}
    cmap[OTHER] = OTHER_COLOR
    return cmap


def fold_others(df: pd.DataFrame, top: list[str], col: str = "author") -> pd.DataFrame:
    """Всех, кроме top, заменяет на «Другие» — больше 8 линий на графике не читаются."""
    out = df.copy()
    out[col] = out[col].where(out[col].isin(top), OTHER)
    return out


def style(fig, height: int = 380):
    fig.update_layout(height=height, margin=dict(l=8, r=8, t=40, b=8),
                      legend_title_text="", hovermode="closest")
    fig.update_xaxes(showgrid=False)
    fig.update_yaxes(gridcolor="rgba(128,128,128,0.15)")
    return fig


def csv_bytes(table: pd.DataFrame) -> bytes:
    return table.to_csv(index=False).encode("utf-8")


# ---------------------------------------------------------------------------
# Боковая панель: источник, чат, настройки
# ---------------------------------------------------------------------------
st.sidebar.title("💬 Telegram-аналитик")

source = st.sidebar.radio("Откуда взять экспорт", ["Загрузить файл", "Путь на диске"],
                          index=1 if DEFAULT_PATH.exists() else 0)
raw, path = None, None
if source == "Загрузить файл":
    uploaded = st.sidebar.file_uploader("result.json из Telegram Desktop", type="json")
    if uploaded:
        raw = uploaded.getvalue()
        key = hashlib.sha1(raw).hexdigest()
else:
    path = st.sidebar.text_input("Путь к result.json", str(DEFAULT_PATH))
    if Path(path).is_file():
        stat = Path(path).stat()
        key = hashlib.sha1(f"{Path(path).resolve()}:{stat.st_mtime}:{stat.st_size}".encode()).hexdigest()
    else:
        st.sidebar.error("Файл не найден")
        path = None

if raw is None and path is None:
    st.title("Telegram-аналитик")
    st.markdown(
        "Загрузите экспорт чата слева.\n\n"
        "**Как получить:** Telegram Desktop → чат → ⋮ → *Экспорт истории чата* → "
        "снимите галочки с медиа → формат **Машиночитаемый JSON**. "
        "Подойдёт и полный экспорт аккаунта (Настройки → Продвинутые → Экспорт данных).\n\n"
        "Файл обрабатывается только на этом компьютере."
    )
    st.stop()

try:
    export = get_export(key, raw, path)
except (ValueError, UnicodeDecodeError) as err:
    st.error(f"Не получилось прочитать JSON: {err}")
    st.stop()

chats = list_chats(export)
if not chats:
    st.error("В файле нет ни одного чата.")
    st.stop()

titles = chat_titles(chats)
# Сортируем выпадающий список по числу сообщений — активные чаты сверху.
order = sorted(range(len(chats)), key=lambda i: -len(chats[i].get("messages", [])))
chat_idx = st.sidebar.selectbox("Чат", order, format_func=lambda i: titles[i])

df = get_chat(key, chat_idx, export)
if df.empty:
    st.warning("В этом чате нет сообщений (только служебные).")
    st.stop()

variant_name = st.sidebar.radio("Слова", list(VARIANTS), index=1,
                                help="Имена собственные (Маша, Москва) можно оставить или вырезать — "
                                     "посчитано оба варианта.")
token_col = VARIANTS[variant_name]
gap = st.sidebar.slider("Пауза, после которой начинается новый разговор, мин", 10, 720,
                        interaction.DEFAULT_GAP_MINUTES, step=10)
min_words = st.sidebar.number_input("Сравнивать авторов, у которых слов не меньше", 1, 10_000, 30)

authors = author_stats(df)
by_activity = authors["author"].tolist()
cmap = color_map(by_activity)
top_authors = by_activity[:len(PALETTE)]

st.sidebar.caption(f"Сообщений: {len(df):,} · участников: {len(authors)}".replace(",", " "))

# Всё, что посчитано, складываем сюда — для кнопки «Скачать всё».
exports: dict[str, pd.DataFrame] = {"authors": authors}

st.title(chats[chat_idx].get("name") or "Чат")
tabs = st.tabs(["Обзор", "Активность", "Слова", "Взаимодействие", "Тональность",
                "Кто написал?", "Скачать"])

# ---------------------------------------------------------------------------
# 1. Обзор
# ---------------------------------------------------------------------------
with tabs[0]:
    days = max((df["date"].max() - df["date"].min()).days, 1)
    c = st.columns(4)
    c[0].metric("Сообщений", f"{len(df):,}".replace(",", " "))
    c[1].metric("Участников", len(authors))
    c[2].metric("Период", f"{df['date'].min():%d.%m.%Y} – {df['date'].max():%d.%m.%Y}")
    c[3].metric("В среднем в день", f"{len(df) / days:.1f}")

    left, right = st.columns([3, 2])
    with left:
        shown = authors.head(20).iloc[::-1]
        fig = px.bar(shown, x="messages", y="author", orientation="h",
                     color_discrete_sequence=[SINGLE],
                     hover_data={"share_pct": True, "avg_length": True},
                     labels={"messages": "Сообщений", "author": "", "share_pct": "Доля, %",
                             "avg_length": "Средняя длина"},
                     title="Кто сколько пишет" + (" (топ-20)" if len(authors) > 20 else ""))
        st.plotly_chart(style(fig, max(260, 26 * len(shown) + 80)), width="stretch")
    with right:
        emojis = top_emoji(df, 15)
        exports["emoji"] = emojis
        st.markdown("**Топ эмодзи**")
        st.dataframe(emojis, hide_index=True, width="stretch",
                     column_config={"emoji": "Эмодзи", "count": "Раз"})
    st.dataframe(authors, hide_index=True, width="stretch",
                 column_config={"author": "Автор", "messages": "Сообщений",
                                "share_pct": "Доля, %", "avg_length": "Средняя длина, симв."})

# ---------------------------------------------------------------------------
# 2. Активность во времени
# ---------------------------------------------------------------------------
with tabs[1]:
    period_name = st.segmented_control("Период", list(timeline.PERIODS), default="Неделя")
    freq = timeline.PERIODS[period_name or "Неделя"]

    act = timeline.activity_over_time(df, freq)
    exports["activity_over_time"] = act
    act_f = fold_others(act, top_authors).groupby(["period", "author"], as_index=False)["messages"].sum()
    fig = px.line(act_f, x="period", y="messages", color="author", color_discrete_map=cmap,
                  category_orders={"author": top_authors + [OTHER]},
                  labels={"period": "", "messages": "Сообщений", "author": "Автор"},
                  title=f"Сообщения по периодам: {period_name.lower() if period_name else 'неделя'}")
    fig.update_traces(line_width=2)
    fig.update_layout(hovermode="x unified")
    st.plotly_chart(style(fig), width="stretch")

    if len(authors) > 1:
        share = timeline.author_share_over_time(df, freq)
        share_f = fold_others(share, top_authors).groupby(["period", "author"], as_index=False)["messages"].sum()
        total = share_f.groupby("period")["messages"].transform("sum")
        share_f["share_pct"] = (share_f["messages"] / total.where(total > 0) * 100).round(1)
        fig = px.area(share_f, x="period", y="share_pct", color="author", color_discrete_map=cmap,
                      category_orders={"author": top_authors + [OTHER]},
                      labels={"period": "", "share_pct": "Доля сообщений, %", "author": "Автор"},
                      title="Кто стал писать больше или меньше (доля в каждом периоде)")
        fig.update_traces(line_width=0)
        fig.update_layout(hovermode="x unified", yaxis_range=[0, 100])
        st.plotly_chart(style(fig), width="stretch")

    left, right = st.columns([3, 2])
    with left:
        heat = timeline.weekday_hour(df)
        fig = px.imshow(heat, color_continuous_scale=SEQUENTIAL, aspect="auto",
                        labels={"x": "Час", "y": "", "color": "Сообщений"},
                        title="Когда пишут: день недели × час")
        fig.update_xaxes(tickmode="linear", dtick=2)
        st.plotly_chart(style(fig, 320), width="stretch")
    with right:
        busiest = timeline.busiest_days(df, 10)
        exports["busiest_days"] = busiest
        st.markdown("**Самые активные дни**")
        st.dataframe(busiest, hide_index=True, width="stretch",
                     column_config={"date": "Дата", "messages": "Сообщений", "top_author": "Больше всех писал"})

# ---------------------------------------------------------------------------
# 3. Слова: леммы, TF-IDF, baseline
# ---------------------------------------------------------------------------
with tabs[2]:
    lem = get_lemmas(key, chat_idx, df)
    words = top_lemmas(lem, token_col, 30)
    names = top_lemmas(lem, "names", n=None)
    exports[f"words_{token_col}"] = words
    exports["names"] = names

    left, right = st.columns([3, 2])
    with left:
        shown = words.iloc[::-1]
        fig = px.bar(shown, x="count", y="word", orientation="h", color_discrete_sequence=[SINGLE],
                     labels={"count": "Раз", "word": ""}, title=f"Топ-30 слов · {variant_name.lower()}")
        st.plotly_chart(style(fig, 26 * len(shown) + 80), width="stretch")
    with right:
        st.markdown("**Найденные имена собственные**")
        st.caption("Вырезаются в варианте «без имён». Бывают ошибки (роза, лев) — поэтому есть оба варианта.")
        st.dataframe(names, hide_index=True, width="stretch", height=420,
                     column_config={"word": "Имя", "count": "Раз"})

    st.subheader("Характерные слова авторов (TF-IDF)")
    tfidf = tfidf_top(lem, token_col, n=20, min_words=min_words)
    exports[f"tfidf_{token_col}"] = tfidf
    if tfidf.empty:
        st.info("Ни у кого нет достаточно слов. Уменьшите порог в боковой панели.")
    else:
        tf_authors = [a for a in by_activity if a in set(tfidf["author"])]
        who = st.selectbox("Автор", tf_authors)
        sub = tfidf[tfidf.author == who].iloc[::-1]
        fig = px.bar(sub, x="tfidf", y="word", orientation="h",
                     color_discrete_sequence=[cmap.get(who, OTHER_COLOR)],
                     hover_data={"count": True}, labels={"tfidf": "Вес TF-IDF", "word": "", "count": "Раз"},
                     title=f"Слова, которые отличают: {who}")
        st.plotly_chart(style(fig, 26 * len(sub) + 80), width="stretch")
        st.caption("Вес выше у слов, которые автор пишет часто, а другие — редко. "
                   "Слова, общие для всех, опускаются вниз.")

    st.subheader("Насколько похож словарь авторов")
    top_n = st.slider("Baseline: сколько частых слов автора сравнивать", 10, 200, 50, step=10)
    base = baseline_overlap(lem, token_col, n=top_n, min_words=min_words)
    sim = tfidf_similarity(lem, token_col, min_words=min_words)
    exports[f"baseline_{token_col}"] = base
    exports[f"similarity_{token_col}"] = sim
    if base.empty:
        st.info("Для сравнения нужно минимум два автора с достаточным числом слов.")
    else:
        pairs = base.merge(sim, on=["author_a", "author_b"])
        st.dataframe(pairs, hide_index=True, width="stretch",
                     column_config={
                         "author_a": "Автор А", "author_b": "Автор Б",
                         "jaccard": st.column_config.ProgressColumn(
                             "Baseline (Жаккар)", min_value=0.0, max_value=1.0, format="%.3f"),
                         "common": f"Общих в топ-{top_n}",
                         "common_words": "Общие слова",
                         "cosine": st.column_config.ProgressColumn(
                             "TF-IDF (косинус)", min_value=0.0, max_value=1.0, format="%.3f"),
                     })
        st.caption("Жаккар — доля общих слов в топах двух авторов. Косинус TF-IDF учитывает и частоты, "
                   "и то, насколько слово редкое. Обе меры от 0 (ничего общего) до 1 (одинаково).")

# ---------------------------------------------------------------------------
# 4. Взаимодействие
# ---------------------------------------------------------------------------
with tabs[3]:
    if len(authors) < 2:
        st.info("В чате один автор — взаимодействовать не с кем.")
    else:
        starters = interaction.conversation_starters(df, gap)
        rtimes = interaction.response_times(df, gap)
        pairs = interaction.reply_pairs(df, gap)
        exports.update(starters=starters, response_times=rtimes, reply_pairs=pairs)
        n_sessions = int(starters["started"].sum())
        st.caption(f"Разговор — серия сообщений без пауз дольше {gap} мин. Таких разговоров: {n_sessions}.")

        left, right = st.columns(2)
        with left:
            shown = starters.head(15).iloc[::-1]
            fig = px.bar(shown, x="started", y="author", orientation="h", color_discrete_sequence=[SINGLE],
                         hover_data={"share_pct": True},
                         labels={"started": "Начал разговоров", "author": "", "share_pct": "Доля, %"},
                         title="Кто первым пишет после паузы")
            st.plotly_chart(style(fig, max(260, 26 * len(shown) + 80)), width="stretch")
        with right:
            shown = rtimes.head(15).iloc[::-1]
            fig = px.bar(shown, x="median_min", y="author", orientation="h", color_discrete_sequence=[SINGLE],
                         hover_data={"replies": True, "p90_min": True},
                         labels={"median_min": "Медиана, мин", "author": "", "replies": "Ответов",
                                 "p90_min": "90% ответов быстрее, мин"},
                         title="Как быстро отвечают (медиана)")
            st.plotly_chart(style(fig, max(260, 26 * len(shown) + 80)), width="stretch")

        kind = st.radio("Что считать ответом", ["Смена автора в разговоре", "Кнопка «Ответить»"],
                        horizontal=True,
                        help="Кнопкой «Ответить» в личных чатах пользуются редко; смена автора работает "
                             "всегда, но в больших группах путает параллельные ветки.")
        col = "implicit" if kind.startswith("Смена") else "explicit"
        matrix_authors = by_activity[:15]
        sub = pairs[pairs.from_author.isin(matrix_authors) & pairs.to_author.isin(matrix_authors)]
        if sub[col].sum() == 0:
            st.info("Таких ответов в чате нет.")
        else:
            m = sub.pivot_table(index="from_author", columns="to_author", values=col, fill_value=0)
            m = m.reindex(index=matrix_authors, columns=matrix_authors, fill_value=0)
            m = m.loc[m.sum(axis=1) > 0, m.sum(axis=0) > 0]
            fig = px.imshow(m, color_continuous_scale=SEQUENTIAL, text_auto=len(m) <= 6, aspect="auto",
                            labels={"x": "Кому отвечают", "y": "Кто отвечает", "color": "Ответов"},
                            title="Кто кому отвечает" + (" (15 самых активных)" if len(authors) > 15 else ""))
            st.plotly_chart(style(fig, max(320, 32 * len(m) + 120)), width="stretch")

# ---------------------------------------------------------------------------
# 5. Тональность
# ---------------------------------------------------------------------------
with tabs[4]:
    if not sentiment.is_available():
        st.warning("Не установлены torch и transformers: `pip install -r requirements.txt`.")
    elif not st.toggle("Посчитать тональность", key=f"sent_{key}_{chat_idx}",
                       help=f"Модель {sentiment.MODEL_NAME} запускается локально. При первом запуске "
                            "она скачивается (~45 МБ)."):
        st.info("Включите переключатель выше. Каждое сообщение получит оценку от −1 (негатив) до +1 (позитив).")
    else:
        sdf = get_sentiment(key, chat_idx, df)
        by_author = sentiment.sentiment_by_author(sdf)
        exports["sentiment_by_author"] = by_author
        exports["sentiment_messages"] = sdf.dropna(subset=["sentiment"])[
            ["date", "author", "text", "neg", "neu", "pos", "sentiment", "sentiment_label"]]

        shown = by_author.head(15)
        long = shown.melt(id_vars="author", value_vars=["negative_pct", "positive_pct"],
                          var_name="kind", value_name="pct")
        long["kind"] = long["kind"].map({"negative_pct": "Негатив", "positive_pct": "Позитив"})
        fig = px.bar(long, x="pct", y="author", color="kind", barmode="group", orientation="h",
                     color_discrete_map={"Негатив": DIVERGING[0], "Позитив": DIVERGING[2]},
                     category_orders={"author": shown["author"].tolist(), "kind": ["Позитив", "Негатив"]},
                     labels={"pct": "Доля сообщений, %", "author": "", "kind": ""},
                     title="Позитивные и негативные сообщения по авторам (остальное — нейтральные)")
        st.plotly_chart(style(fig, max(300, 44 * len(shown) + 80)), width="stretch")

        period_name = st.segmented_control("Период", ["Неделя", "Месяц"], default="Месяц", key="sent_period")
        sfreq = timeline.PERIODS[period_name or "Месяц"]
        over = fold_others(sdf.dropna(subset=["sentiment"]), top_authors)
        over = sentiment.sentiment_over_time(over, sfreq)
        over = over[over["messages"] >= 5]  # среднее по 1–2 сообщениям — шум
        fig = px.line(over, x="period", y="mean", color="author", color_discrete_map=cmap, markers=True,
                      category_orders={"author": top_authors + [OTHER]},
                      hover_data={"messages": True},
                      labels={"period": "", "mean": "Средняя тональность", "author": "Автор",
                              "messages": "Сообщений"},
                      title="Тональность во времени (периоды, где у автора ≥ 5 сообщений)")
        fig.add_hline(y=0, line_color="rgba(128,128,128,0.5)", line_width=1)
        fig.update_traces(line_width=2, marker_size=8)
        fig.update_layout(hovermode="x unified")
        st.plotly_chart(style(fig), width="stretch")

        left, right = st.columns(2)
        cfg = {"date": st.column_config.DatetimeColumn("Дата", format="DD.MM.YYYY HH:mm"),
               "author": "Автор", "text": "Текст",
               "sentiment": st.column_config.NumberColumn("Оценка", format="%.2f")}
        with left:
            st.markdown("**Самые позитивные**")
            st.dataframe(sentiment.extreme_messages(sdf, 10, positive=True), hide_index=True,
                         width="stretch", column_config=cfg)
        with right:
            st.markdown("**Самые негативные**")
            st.dataframe(sentiment.extreme_messages(sdf, 10, positive=False), hide_index=True,
                         width="stretch", column_config=cfg)
        st.caption("Модель обучена на отзывах и постах, а не на переписках: сарказм и мат она понимает плохо. "
                   "Смотрите на тенденции, а не на отдельные сообщения.")

# ---------------------------------------------------------------------------
# 6. Определение автора
# ---------------------------------------------------------------------------
with tabs[5]:
    st.markdown("Модель учится угадывать автора по тексту сообщения. Если она заметно обгоняет "
                "baseline — у участников действительно разный стиль.")
    c = st.columns(2)
    min_msgs = c[0].number_input("Минимум сообщений у автора (от 2 слов)", 10, 5000, 30)
    max_auth = c[1].number_input("Сколько самых активных авторов взять", 2, 30, 10)
    result = get_authorship(key, chat_idx, int(min_msgs), int(max_auth), get_lemmas(key, chat_idx, df))
    if result is None:
        st.info("Нужно минимум два автора с достаточным числом сообщений. Уменьшите порог.")
    else:
        exports.update(authorship_scores=result["scores"], authorship_report=result["report"])
        st.caption(f"Авторов: {len(result['authors'])} · обучение: {result['n_train']} сообщ. · "
                   f"проверка: {result['n_test']} сообщ. (20%, модель их не видела)")

        scores = result["scores"]
        best_base = scores.iloc[1:]["macro_f1"].max()
        gain = scores.iloc[0]["macro_f1"] - best_base
        c = st.columns(3)
        c[0].metric("Модель, macro F1", f"{scores.iloc[0]['macro_f1']:.2f}",
                    f"{gain:+.2f} к лучшему baseline")
        c[1].metric("Модель, accuracy", f"{scores.iloc[0]['accuracy']:.0%}")
        c[2].metric("Угадывание наугад", f"{1 / len(result['authors']):.0%}")

        long = scores.melt(id_vars="method", var_name="metric", value_name="value")
        long["metric"] = long["metric"].map({"accuracy": "Accuracy", "macro_f1": "Macro F1"})
        fig = px.bar(long, x="value", y="method", color="metric", barmode="group", orientation="h",
                     color_discrete_sequence=PALETTE[:2], range_x=[0, 1],
                     category_orders={"method": scores["method"].tolist()},
                     labels={"value": "", "method": "", "metric": ""},
                     title="Модель против baseline")
        st.plotly_chart(style(fig, 300), width="stretch")

        left, right = st.columns([3, 2])
        with left:
            fig = px.imshow(result["confusion"], color_continuous_scale=SEQUENTIAL, zmin=0, zmax=1,
                            text_auto=".0%" if len(result["authors"]) <= 6 else False, aspect="auto",
                            labels={"x": "Модель решила", "y": "На самом деле", "color": "Доля"},
                            title="С кем модель путает авторов")
            st.plotly_chart(style(fig, max(320, 36 * len(result["authors"]) + 120)), width="stretch")
        with right:
            st.markdown("**Качество по авторам**")
            st.dataframe(result["report"], hide_index=True, width="stretch",
                         column_config={"author": "Автор", "precision": "Точность", "recall": "Полнота",
                                        "f1-score": "F1", "support": "Сообщений в проверке"})

        st.subheader("Кто бы это написал?")
        text = st.text_input("Введите сообщение", placeholder="например: ахах ну давай завтра")
        if text.strip():
            probs = authorship.predict_author(result["model"], text)
            fig = px.bar(probs.iloc[::-1], x="probability", y="author", orientation="h",
                         color="author", color_discrete_map=cmap, range_x=[0, 1],
                         labels={"probability": "Вероятность", "author": ""})
            fig.update_layout(showlegend=False)
            st.plotly_chart(style(fig, max(200, 30 * len(probs) + 60)), width="stretch")

# ---------------------------------------------------------------------------
# 7. Скачать
# ---------------------------------------------------------------------------
with tabs[6]:
    st.markdown("Все таблицы, посчитанные для этого чата, одним архивом CSV. "
                "Тональность и определение автора попадут в архив, если их вкладки уже открывались.")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, table in exports.items():
            z.writestr(f"{name}.csv", csv_bytes(table))
    st.download_button("Скачать всё (ZIP)", buf.getvalue(), file_name=f"chat_{chat_idx + 1}.zip",
                       mime="application/zip", type="primary")
    st.write(", ".join(f"`{n}.csv`" for n in exports))
