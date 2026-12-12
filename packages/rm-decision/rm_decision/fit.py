"""Optional PyTorch training. Export a portable JSON network for CPU inference."""
import argparse
import os
from pathlib import Path

import torch
from torch import distributed as dist, nn
from torch.nn.parallel import DistributedDataParallel

from .__main__ import rows, save
from .model import FEATURES, MLP, predict, training_set


def fit(data, metadata, device, world, rank, epochs):
    torch.manual_seed(74)
    x = torch.tensor([x for x, _ in data], device=device)
    y = torch.tensor([y for _, y in data], device=device, dtype=torch.float32)
    width = 32
    net = nn.Sequential(nn.Linear(len(FEATURES), width, bias=False), nn.ReLU(), nn.Linear(width, 1)).to(device)
    module = net
    if world > 1:
        module = DistributedDataParallel(net, device_ids=[device.index] if device.type == "cuda" else None)
    optimizer = torch.optim.AdamW(module.parameters(), lr=0.01)
    loss_fn = nn.BCEWithLogitsLoss()
    # All ranks shuffle identically, then take disjoint shards of each global batch.
    rng = torch.Generator().manual_seed(74)
    for _ in range(epochs):
        order = torch.randperm(len(data), generator=rng)
        if len(order) % world:
            order = torch.cat((order, order[:world - len(order) % world]))
        for index in order[rank::world].split(512):
            index = index.to(device)
            optimizer.zero_grad(set_to_none=True)
            loss = loss_fn(module(x[index]).flatten(), y[index])
            loss.backward()
            optimizer.step()
    result = dict(schema=MLP, features=list(FEATURES), hidden=net[0].weight.detach().tolist(),
                  weights=[net[2].bias.item()] + net[2].weight.detach().flatten().tolist(),
                  epochs=epochs, world_size=world, **metadata)
    expected = torch.sigmoid(net(x[:64])).detach().flatten().tolist()
    if any(abs(predict(result, row) - score) > 0.0001 for (row, _), score in zip(data, expected)):
        raise ValueError("export parity failed")
    return result


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("trace", type=Path)
    p.add_argument("output", type=Path)
    p.add_argument("--device", choices=("cuda", "cpu"), default="cuda")
    p.add_argument("--epochs", type=int, default=60)
    args = p.parse_args()
    world = int(os.environ.get("WORLD_SIZE", "1"))
    rank = int(os.environ.get("RANK", "0"))
    local = int(os.environ.get("LOCAL_RANK", "0"))
    if world not in (1, 2) or not 1 <= args.epochs <= 1000:
        p.error("expected one or two workers and 1..1000 epochs")
    if args.output.exists():
        p.error("output file already exists")
    data, metadata = training_set(rows(args.trace))
    device = torch.device("cpu")
    if args.device == "cuda":
        if torch.cuda.device_count() < world:
            p.error("not enough local CUDA devices")
        torch.cuda.set_device(local)
        device = torch.device("cuda", local)
    if world > 1:
        dist.init_process_group("nccl" if device.type == "cuda" else "gloo")
    try:
        model = fit(data, metadata, device, world, rank, args.epochs)
        if rank == 0:
            save(args.output, model)
    finally:
        if world > 1:
            dist.destroy_process_group()


if __name__ == "__main__":
    main()
