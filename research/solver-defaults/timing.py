"""Presentation of the measured developer/default runtime ratio as a speedup."""

HEADING = "Время работы с настройками от разработчиков vs с настройками по умолчанию"
LEGEND = "Коэффициент ускорения = время по умолчанию / время с настройками разработчиков. Больше 1 — быстрее, меньше 1 — медленнее."


def speedup(ratio):
    if ratio is None:
        return "—"
    value = f"{1 / ratio:.2f}"
    if value == "1.00":
        return "×1.00"
    style, label = ("faster", "быстрее") if ratio < 1 else ("slower", "медленнее")
    return f'<strong class="{style}" title="{label}">×{value}</strong>'
