SHELL := /bin/bash

.DEFAULT_GOAL := start

ifneq ($(origin FLEET_SSH_DIR), undefined)
export FLEET_SSH_DIR
endif
ifneq ($(origin FLEET_SSH_KEY_PATH), undefined)
export FLEET_SSH_KEY_PATH
endif
ifneq ($(origin FLEET_HOSTS_CSV), undefined)
export FLEET_HOSTS_CSV
endif
ifneq ($(origin FLEET_START_TIMEOUT_SECONDS), undefined)
export FLEET_START_TIMEOUT_SECONDS
endif

.PHONY: start start-existing test prepare repair-ssh enroll-hosts status check hooks

hooks:
	pre-commit install --hook-type pre-commit --hook-type pre-push

check:
	pre-commit run --all-files
	bash scripts/check-backend.sh
	npm --prefix frontend test
	npm --prefix frontend run build
	cargo test --locked --manifest-path tools/dgx-doc-ingester/Cargo.toml

start start-existing:
	@./scripts/start.sh $@

test:
	@./scripts/start.sh test

prepare:
	@./scripts/start.sh prepare

repair-ssh:
	@./scripts/start.sh repair-ssh

enroll-hosts:
	@./scripts/start.sh enroll-hosts

status:
	@./scripts/start.sh status
