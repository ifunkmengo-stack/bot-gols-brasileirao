ARG BOT_IMAGE=nione-goalbot:recibos-20261129
FROM ${BOT_IMAGE}
USER root
COPY --chmod=0444 recibos.py canal_publico.py espn_page.py espn_live.py penalty_text.py site_queue.py premier.py sites.py integrar.py /app/
RUN python /app/integrar.py
USER 10001:10001
