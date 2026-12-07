# setup_scenarios.ps1
# Deploys all three broken scenarios into sre-lab.
# Run this BEFORE python main.py for each demo.
#
# Prerequisites: kubectl configured, sre-lab namespace exists.
#   kubectl create namespace sre-lab  (if needed)

param(
    [Parameter(Mandatory=$true)]
    [ValidateSet("crashloop", "oomkilled", "failedscheduling", "imagepull", "clean")]
    [string]$Scenario
)

$ns = "sre-lab"

switch ($Scenario) {

    "crashloop" {
        Write-Host "Deploying CrashLoopBackOff scenario via Python (avoids PowerShell JSON issues)..."
        python setup_crashloop.py
    }

    "oomkilled" {
        Write-Host "Deploying OOMKilled scenario..."
        kubectl apply -f scenarios/oomkilled-demo.yaml
        Write-Host "Waiting for OOMKilled to appear (stress will exceed 64Mi limit)..."
        Start-Sleep -Seconds 20
        kubectl get pods -n $ns
    }

    "failedscheduling" {
        Write-Host "Deploying FailedScheduling scenario (999Gi memory request)..."
        kubectl apply -f scenarios/failedscheduling-demo.yaml
        Start-Sleep -Seconds 5
        kubectl get pods -n $ns
        Write-Host ""
        Write-Host "Event:"
        kubectl get events -n $ns --field-selector reason=FailedScheduling
    }

    "imagepull" {
        Write-Host "Deploying ImagePullBackOff scenario..."
        # First deploy with a good image to create a healthy ReplicaSet
        kubectl apply -f scenarios/imagepull-demo.yaml
        Write-Host "Waiting for healthy ReplicaSet to form..."
        kubectl rollout status deployment/imagepull-demo -n $ns --timeout=60s
        # Then break it
        kubectl set image deployment/imagepull-demo nginx=nginx:999999 -n $ns
        Write-Host "Broke the image. Waiting for ImagePullBackOff..."
        Start-Sleep -Seconds 15
        kubectl get pods -n $ns
    }

    "clean" {
        Write-Host "Cleaning up all demo deployments..."
        kubectl delete deployment crashloop-demo     -n $ns --ignore-not-found
        kubectl delete deployment oomkilled-demo     -n $ns --ignore-not-found
        kubectl delete deployment failedscheduling-demo -n $ns --ignore-not-found
        kubectl delete deployment imagepull-demo     -n $ns --ignore-not-found
        Write-Host "Done."
    }
}
