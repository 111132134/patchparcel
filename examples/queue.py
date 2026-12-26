"""Sample tracked source for a parcel."""

def next_track(queue):
    if not queue:
        return None
    return queue.pop(0)


def queue_length(queue):
    return len(queue)
