# x86_64 Linux build environment for QNX SDP 8.0 on a Mac (the SDP's host tools are Linux/Windows
# only). A slim version of QNX's own gitlab.com/qnx/projects/docker-mac image: no ROS2, no venv.
# The SDP itself is NOT in the image: ~/qnx800 and the licence in ~ are mounted from the Mac at the
# same path, so licences stay on the Mac and nothing QNX-licensed ends up in an image layer.
# Built and started by target/vm/qnx.sh up.
FROM --platform=linux/amd64 ubuntu:22.04

ARG DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends \
        bash bc ca-certificates cpio file git iproute2 less locales make net-tools \
        openssh-client perl python3 rsync sudo unzip xz-utils zip \
    && locale-gen en_US.UTF-8 && rm -rf /var/lib/apt/lists/*
ENV LANG=en_US.UTF-8 LC_ALL=en_US.UTF-8

# Same user, ids and home path as on the Mac, so files written to the mounted home keep their owner
# and $HOME/.qnx (licence) and $HOME/qnx800 resolve to the Mac's copies.
ARG USER_NAME
ARG USER_ID
ARG GROUP_ID
ARG HOME_DIR
RUN (getent group "${GROUP_ID}" || groupadd --gid "${GROUP_ID}" "${USER_NAME}") \
    && useradd --uid "${USER_ID}" --gid "${GROUP_ID}" --no-create-home --home-dir "${HOME_DIR}" \
        --shell /bin/bash "${USER_NAME}" \
    && echo "${USER_NAME} ALL=(ALL) NOPASSWD:ALL" > /etc/sudoers.d/qnx
USER ${USER_NAME}
ENV PS1='[qnx] \w$ '
CMD ["sleep", "infinity"]
