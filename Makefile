# agent-email: install the command, the one Google command, the skill and the background service.
SHELL := /bin/bash

SKILL     := agent-email
HOME_DIR  := $(HOME)/.agent-email
SHARE     := $(HOME)/.local/share/agent-email
BIN       := $(HOME)/.local/bin/agent-email
LABEL     := com.agent-email.listener
UNIT      := agent-email
# One service per workspace: the main folder, plus each company folder inside it with its own config.json.
HOMES     := $(HOME_DIR) $(filter-out $(HOME_DIR)/approvals-settings $(HOME_DIR)/sent $(HOME_DIR)/inbound $(HOME_DIR)/inbox $(HOME_DIR)/logs,$(patsubst %/config.json,%,$(wildcard $(HOME_DIR)/*/config.json)))
UID       := $(shell id -u)
TOOL_DIRS := $(shell for t in herdr aim uv; do p=$$(command -v $$t 2>/dev/null) && dirname "$$p"; done | awk '!seen[$$0]++' | paste -sd: -)
SERVICE_PATH := $(HOME)/.local/bin:$(HOME)/.cargo/bin:$(TOOL_DIRS):/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin
SKILL_DIRS := $(HOME)/.agents/skills $(HOME)/.claude/skills

# The main workspace's service is $(LABEL); another workspace's adds its folder name: $(LABEL).<name>.
# On Linux the systemd units are $(UNIT) and $(UNIT)-<name>.
label_for = if [ "$(1)" = "$(HOME_DIR)" ]; then echo $(LABEL); else echo $(LABEL).$$(basename $(1)); fi
unit_for = if [ "$(1)" = "$(HOME_DIR)" ]; then echo $(UNIT); else echo $(UNIT)-$$(basename $(1)); fi

.PHONY: install install_cli install_skill machine_file install_service links verify_install test

# MACHINE names this machine, once: make install MACHINE=laptop. GWS_BIN is the real Google CLI, if it isn't found.
install: install_cli install_skill machine_file install_service
	@for home in $(HOMES); do echo "== $$home"; AGENT_EMAIL_HOME=$$home $(BIN) doctor || exit 1; done
	@echo "Installed. 'make links' then points the gws commands here."

install_cli:
	@test -f "$(HOME_DIR)/config.json" || { mkdir -p "$(HOME_DIR)"; cp config.example.json "$(HOME_DIR)/config.json"; echo "Fill in $(HOME_DIR)/config.json (see README), then run make install again."; exit 1; }
	uv tool install --force --reinstall .
	@mkdir -p "$(SHARE)"
	@install -m 755 bin/gws-account "$(SHARE)/gws-account"

# Symlinked directly to the repo skill so updates propagate immediately without stale copies.
install_skill:
	@for dir in $(SKILL_DIRS); do \
		mkdir -p "$$dir"; \
		rm -rf "$$dir/$(SKILL)"; \
		ln -s "$(CURDIR)/skills/$(SKILL)" "$$dir/$(SKILL)"; \
		echo "skill linked in $$dir/$(SKILL) -> $(CURDIR)/skills/$(SKILL)"; \
	done

machine_file:
	@test -f "$(HOME_DIR)/machine.json" || { \
		test -n "$(MACHINE)" || { echo "Say which machine this is: make install MACHINE=<name>"; exit 1; }; \
		gws_bin="$(GWS_BIN)"; \
		if [ -z "$$gws_bin" ]; then for c in /opt/homebrew/bin/gws /usr/local/bin/gws; do [ -x "$$c" ] && gws_bin=$$c && break; done; fi; \
		test -n "$$gws_bin" || { echo "Couldn't find the Google CLI; set GWS_BIN"; exit 1; }; \
		printf '{"name": "%s", "gws_bin": "%s"}\n' "$(MACHINE)" "$$gws_bin" > "$(HOME_DIR)/machine.json"; \
	}

install_service:
	@for home in $(HOMES); do \
		mkdir -p "$$home/logs"; \
		label=$$($(call label_for,$$home)); unit=$$($(call unit_for,$$home)); \
		if [ "$$(uname)" = "Darwin" ]; then \
			plist="$(HOME)/Library/LaunchAgents/$$label.plist"; \
			new=$$(sed -e "s|@LABEL@|$$label|g" -e 's|@BIN@|$(BIN)|g' -e 's|@HOME@|$(HOME)|g' \
			    -e "s|@AGENT_EMAIL_HOME@|$$home|g" -e 's|@PATH@|$(SERVICE_PATH)|g' launchd/listener.plist.in); \
			if [ "$$(cat "$(HOME)/.config/launch-agents/session-type" 2>/dev/null)" = Background ]; then \
				sh launchd/background.sh "$$label" "$$plist" "$$new" || exit 1; continue; \
			fi; \
			if launchctl print gui/$(UID)/$$label >/dev/null 2>&1 && [ "$$new" = "$$(cat "$$plist" 2>/dev/null)" ]; then \
				launchctl kickstart -k gui/$(UID)/$$label; echo "service $$label restarted"; continue; \
			fi; \
			launchctl bootout gui/$(UID)/$$label 2>/dev/null || true; sleep 1; \
			mkdir -p "$(HOME)/Library/LaunchAgents"; printf '%s\n' "$$new" > "$$plist"; \
			launchctl bootstrap gui/$(UID) "$$plist" || launchctl bootstrap user/$(UID) "$$plist"; echo "service $$label started"; \
		else \
			mkdir -p "$(HOME)/.config/systemd/user"; \
			sed -e 's|@BIN@|$(BIN)|g' -e 's|@HOME@|$(HOME)|g' -e "s|@AGENT_EMAIL_HOME@|$$home|g" \
			    -e 's|@PATH@|$(SERVICE_PATH)|g' systemd/agent-email.service.in > "$(HOME)/.config/systemd/user/$$unit.service"; \
			systemctl --user daemon-reload; systemctl --user enable --now $$unit.service; systemctl --user restart $$unit.service; echo "service $$unit started"; \
		fi; \
	done

links:
	@for home in $(HOMES); do AGENT_EMAIL_HOME=$$home $(BIN) links || exit 1; done

verify_install:
	@for dir in $(SKILL_DIRS); do diff -rq "skills/$(SKILL)" "$$dir/$(SKILL)" >/dev/null || { echo "FAIL: $$dir/$(SKILL) differs from the repo"; exit 1; }; done
	@for home in $(HOMES); do echo "== $$home"; AGENT_EMAIL_HOME=$$home $(BIN) doctor || exit 1; done

test:
	uv run pytest -q
