"""Deterministic, attributed summaries when generative synthesis cannot run."""
from .assistant_help import normalized

LABELS = {
    'fr': ('Résumé des données disponibles', 'Ouvert', 'Fermé', 'Ouverture à confirmer', 'Neige', 'estimée par modèle', 'signalée par la communauté', 'Météo non renseignée', 'Neige non renseignée', 'Relevé', 'Actualités récentes', 'Aucune donnée récente ne permet de répondre. Consultez une station ou demandez comment utiliser les stories et le covoiturage.'),
    'pt': ('Resumo dos dados disponíveis', 'Aberta', 'Fechada', 'Abertura a confirmar', 'Neve', 'estimada por modelo', 'informada pela comunidade', 'Tempo não informado', 'Neve não informada', 'Observação', 'Notícias recentes', 'Não há dados recentes para responder. Consulte uma estação ou pergunte como usar stories e caronas.'),
    'en': ('Summary of available data', 'Open', 'Closed', 'Opening to be confirmed', 'Snow', 'model estimate', 'community report', 'Weather unavailable', 'Snow unavailable', 'Observed', 'Recent news', 'No recent data answers this question. Open a resort or ask how to use stories and carpooling.'),
    'es': ('Resumen de los datos disponibles', 'Abierta', 'Cerrada', 'Apertura por confirmar', 'Nieve', 'estimación del modelo', 'informe comunitario', 'Tiempo sin datos', 'Nieve sin datos', 'Observación', 'Noticias recientes', 'No hay datos recientes para responder. Consulte una estación o pregunte cómo usar stories y viajes compartidos.'),
    'it': ('Riepilogo dei dati disponibili', 'Aperta', 'Chiusa', 'Apertura da confermare', 'Neve', 'stima del modello', 'segnalata dalla comunità', 'Meteo senza dati', 'Neve senza dati', 'Osservazione', 'Notizie recenti', 'Non ci sono dati recenti per rispondere. Consulta una stazione o chiedi come usare stories e passaggi condivisi.'),
    'de': ('Zusammenfassung der verfügbaren Daten', 'Geöffnet', 'Geschlossen', 'Öffnung zu bestätigen', 'Schnee', 'Modellschätzung', 'Community-Meldung', 'Keine Wetterdaten', 'Keine Schneedaten', 'Beobachtung', 'Aktuelle Nachrichten', 'Keine aktuellen Daten verfügbar. Öffne ein Skigebiet oder frage nach Stories und Fahrgemeinschaften.'),
}


def response_language(question, interface='fr'):
    import re
    text = normalized(question)
    for language, words in (
        ('pt', r'\b(qual|quais|como|neve|tempo|estacao|estacoes|carona|cadastrar|aplicacao)\b'),
        ('en', r'\b(what|which|how|weather|snow|carpooling)\b'),
        ('fr', r'\b(quel|quelles|quelle|comment|meteo|neige|covoiturage)\b'),
    ):
        if re.search(words, text):
            return language
    return interface.split('-')[0] if interface.split('-')[0] in LABELS else 'fr'


def stamp(value):
    if hasattr(value, 'isoformat'):
        return value.isoformat()
    return str(value or '')


def source_summary(question, sources, language):
    labels = LABELS[language]
    text = normalized(question)
    news_question = any(word in text for word in ('actualit', 'noticia', 'news', 'evenement', 'eventos'))
    lines = [labels[0]]
    for source in sources:
        data = source['data']
        reference = f"[{source['id']}]"
        if 'station' in data and not news_question:
            opening = data['opening_and_pass']
            status = {'open': labels[1], 'closed': labels[2]}.get(opening.get('status'), labels[3])
            facts = [status]
            snow = data.get('snow')
            if snow is not None and snow.get('cm') is not None:
                origin = {'open_meteo': labels[5], 'community': labels[6]}.get(snow.get('source'), '')
                facts.append(f"{labels[4]} {snow['cm']} cm" + (f' ({origin})' if origin else ''))
                if snow.get('observed_at'):
                    facts.append(f"{labels[9]} {stamp(snow['observed_at'])}")
            else:
                facts.append(labels[8])
            weather = data.get('weather') or {}
            if weather.get('temperature_c') is not None:
                facts.append(f"{weather['temperature_c']} °C")
                if weather.get('observed_at'):
                    facts.append(f"{labels[9]} {stamp(weather['observed_at'])}")
            else:
                facts.append(labels[7])
            if opening.get('adult_day_price'):
                facts.append(str(opening['adult_day_price']))
            bulletin = data.get('bulletin') or {}
            if bulletin.get('observed_at'):
                facts.append(f"{labels[9]} {stamp(bulletin['observed_at'])}")
            lines.append(f"• {data['station']} — " + ' · '.join(facts) + f' {reference}')
        elif 'station' not in data and news_question:
            lines.append(f"• {source['title']} — {stamp(data.get('published_at'))}\n{data.get('summary', '')} {reference}")
    if len(lines) == 1:
        return labels[11]
    return '\n\n'.join(lines)
