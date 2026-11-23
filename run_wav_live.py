"""Play a WAV using the shared live pipeline and the output DAC clock."""
from live_publisher import Publisher, content_time, ready_time


def main():
    from live_runner import main as run
    return run(capture=False)


if __name__ == "__main__":
    main()
