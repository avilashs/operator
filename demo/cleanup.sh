#!/usr/bin/env bash
kubectl delete -f demo/filler.yaml --ignore-not-found
kubectl delete -k deploy/ --ignore-not-found
