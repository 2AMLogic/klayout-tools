# Tagged remote compute for heavy workloads

Run long simulations, renders and PDK checks on a worker while keeping Git
and forge work on the operator host. For batch simulation, submit the
request to the existing Spot fleet with `klt sim --backend batch`. See the
[batch backend instructions](../cli/sim.md#batch-backend) and the
[remote evidence guide](remote-evidence-runs.md) for collecting and
checking results. Use the steps below when a workload needs an interactive
EC2 host.

## Find a host

Use the scoped AWS credentials from the operator handoff (2am#999) on the
operator host. The account is `221082181346` and the region is `us-east-1`.
Confirm the account and inspect the inventory before reserving capacity.

```sh
aws sts get-caller-identity --region us-east-1 --query Account --output text
aws ec2 describe-instances --region us-east-1 \
  --filters 'Name=tag:repo-remote,Values=klayout-tools' \
            'Name=instance-state-name,Values=pending,running,stopping,stopped' \
  --query 'Reservations[].Instances[].{ID:InstanceId,State:State.Name,Type:InstanceType,IP:PublicIpAddress,Tags:Tags}' \
  --output json
```

The legacy `repo-remote=klayout-tools` tag identifies the resources covered by
the `RepoRemoteCollaborator` IAM policy. Exclude every `Fleet=loom` instance.
Confirm that a running host is available with its current operator before
sharing it. To reuse a stopped host, record its verified ID as `INSTANCE_ID`
in the local shell and run:

```sh
aws ec2 start-instances --region us-east-1 --instance-ids "$INSTANCE_ID"
```

## Launch an interactive host

1. In the EC2 console, select **US East (N. Virginia)**. Review the hourly
   instance cost and EBS storage cost before launch. The reference size is
   `m5.2xlarge` (8 vCPU, 32 GiB RAM) with a 100 GiB disk. The account
   shares its on-demand vCPU quota with the fleet. Agree any request over
   8 vCPU or for a GPU with the fleet operator first.
2. Select the approved Ubuntu image, subnet and SSH key pair. Use the
   scoped security group with inbound TCP 22 restricted to the operator's
   address. Apply the legacy project tag above to the instance, its EBS
   volumes and any project security group or key pair created for it.
3. Select **Stop** for instance-initiated shutdown. Use an image configured
   to shut down after 120 minutes without an SSH session or active work,
   or have the operator configure and verify that idle guard during setup.
   The EC2 shutdown setting alone only determines what happens when the
   guest powers off.
4. Launch one instance and record its ID as `INSTANCE_ID`. Keep the AWS
   credentials and the private half of the SSH key on the operator host.

## Connect and finish

Wait for the instance to run, then obtain its current address. A stopped
host can receive a different address when it starts. Set `SSH_KEY` to the
local private key matching the chosen EC2 key pair. For a private subnet,
use the address and SSH route in the operator handoff. Verify the host key
for this instance when connecting for the first time.

```sh
aws ec2 wait instance-running --region us-east-1 --instance-ids "$INSTANCE_ID"
HOST_IP=$(aws ec2 describe-instances --region us-east-1 --instance-ids "$INSTANCE_ID" \
  --query 'Reservations[0].Instances[0].PublicIpAddress' --output text)
ssh -i "$SSH_KEY" "ubuntu@$HOST_IP"
```

Collect the results before shutting down. Check the instance ID and tags in
the inventory again and choose the operation that fits the job.

- **Keep the disk for another session.** Stop the instance. EBS storage
  continues to incur charges while the instance is stopped.

  ```sh
  aws ec2 stop-instances --region us-east-1 --instance-ids "$INSTANCE_ID"
  ```

- **Retire the host.** Verify that the artifacts have been retrieved and
  review each volume's delete-on-termination setting. Terminate the
  instance, then check for surviving project volumes and release unused
  resources through the operator.

  ```sh
  aws ec2 terminate-instances --region us-east-1 --instance-ids "$INSTANCE_ID"
  aws ec2 wait instance-terminated --region us-east-1 --instance-ids "$INSTANCE_ID"
  aws ec2 describe-volumes --region us-east-1 \
    --filters 'Name=tag:repo-remote,Values=klayout-tools' \
    --query 'Volumes[].{ID:VolumeId,State:State,SizeGiB:Size}' --output table
  ```
