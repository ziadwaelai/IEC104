# Independent IEC 104 device: IEC104-RTU-Simulator (github.com/med7at69/IEC104-RTU-Simulator, GPL-3.0)
# Not built on our code or library. Its desktop window is shown in the browser:
#   http://localhost:6080/vnc.html?autoconnect=1&resize=scale
FROM debian:bookworm-slim
RUN apt-get update && apt-get install -y --no-install-recommends \
        python3 python3-tk xvfb x11vnc novnc websockify fluxbox git ca-certificates \
    && rm -rf /var/lib/apt/lists/*

# fixed version of the simulator (downloaded at build time, not stored in this repo)
ARG SIM_COMMIT=3a36ca2617d19e8caa3679c71d58217966a24b31
RUN git init /opt/iec104rs && cd /opt/iec104rs \
    && git remote add origin https://github.com/med7at69/IEC104-RTU-Simulator.git \
    && git fetch --depth 1 origin "$SIM_COMMIT" && git checkout FETCH_HEAD \
    && rm -rf .git bin images

# working folder: settings (iec104rs.csv) and points (data/test.csv) are mounted here by docker-compose
WORKDIR /sim
RUN mkdir -p data log
COPY thirdparty/start.sh /start.sh
RUN sed -i 's/\r$//' /start.sh && chmod +x /start.sh
EXPOSE 2405 6080
CMD ["/start.sh"]
