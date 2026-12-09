#!/usr/bin/env bash
# Live demo: watch a volume fill up and get expanded before it hits 100%.
# Usage: STORAGE_CLASS=managed-csi ./demo/run.sh   (any StorageClass with allowVolumeExpansion: true)
set -euo pipefail
cd "$(dirname "$0")/.."
SC="${STORAGE_CLASS:-managed-csi}"

kubectl get storageclass "$SC" -o jsonpath='{.allowVolumeExpansion}' | grep -q true \
  || { echo "StorageClass $SC does not allow volume expansion"; exit 1; }

kubectl apply -k deploy/
kubectl -n pvc-resizer set env deployment/pvc-resizer INTERVAL_SECONDS=20
sed "s/storageClassName: managed-csi/storageClassName: $SC/" demo/filler.yaml | kubectl apply -f -

echo "Watching (Ctrl-C to stop): size requested, real capacity, and the resizer's events"
while true; do
  clear
  kubectl -n demo get pvc data-filler \
    -o custom-columns=PVC:.metadata.name,REQUESTED:.spec.resources.requests.storage,CAPACITY:.status.capacity.storage,LAST-RESIZE:'.metadata.annotations.pvc-resizer\.techieowl\.io/last-resize'
  echo; kubectl -n demo exec deploy/filler -- df -h /data | tail -1 || true
  echo; kubectl -n demo get events --field-selector involvedObject.name=data-filler --sort-by=.lastTimestamp | tail -5
  sleep 5
done
