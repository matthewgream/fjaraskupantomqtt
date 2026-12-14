
#
# needs python3 (>= 3.11), python3-venv, and BlueZ (bluetoothd) with an adapter
#

TARGET = fjaraskupantomqtt
HOSTNAME = $(shell hostname)
CFG_SRC := $(if $(wildcard $(TARGET).$(HOSTNAME).cfg),$(TARGET).$(HOSTNAME).cfg,$(TARGET).cfg)
VENV = .venv

##

all: $(VENV)
$(VENV): requirements.txt
	python3 -m venv $(VENV)
	$(VENV)/bin/pip install -q --upgrade pip
	$(VENV)/bin/pip install -q -r requirements.txt
	touch $(VENV)
clean:
	rm -rf $(VENV) __pycache__ include/__pycache__
lint: $(VENV)
	$(VENV)/bin/python -m py_compile $(TARGET).py include/*.py
# against a hood that's made up, on a broker of its own (needs mosquitto)
check: $(VENV)
	PYTHONDONTWRITEBYTECODE=1 $(VENV)/bin/python test/test_hood.py
test: $(VENV)
	$(VENV)/bin/python -u $(TARGET).py --config $(CFG_SRC) --debug true
# the hoods heard in 15 s, with their addresses: only listening
scan: $(VENV)
	$(VENV)/bin/python -m fjaraskupan scan --timeout 15
.PHONY: all clean lint check test scan

##

DEFAULT_DIR = /etc/default
SYSTEMD_DIR = /etc/systemd/system
define install_systemd_service
	-systemctl disable $(2) 2>/dev/null || true
	cp $(1).service $(SYSTEMD_DIR)/$(2).service
	systemctl daemon-reload
	systemctl enable $(2)
	systemctl restart $(2) || echo "Warning: Failed to start $(2)"
endef
install_systemd_service: $(TARGET).service
	$(call install_systemd_service,$(TARGET),$(TARGET))
install_default: $(CFG_SRC)
	@echo "installing config from $(CFG_SRC)"
	install -m 644 $(CFG_SRC) $(DEFAULT_DIR)/$(TARGET)
# its huustool tool: linked where huustool finds the tools (and ./hood.js runs on its own, after npm install)
TOOL = hood
TOOL_DIR = /usr/local/lib/huustool
install_tool: $(TOOL).js
	mkdir -p $(TOOL_DIR)
	ln -sf $(CURDIR)/$(TOOL).js $(TOOL_DIR)/$(TOOL).js
install: $(VENV) install_default install_systemd_service install_tool
restart:
	systemctl restart $(TARGET)
.PHONY: install install_default install_systemd_service install_tool restart
