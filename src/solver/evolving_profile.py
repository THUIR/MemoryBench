from typing import Dict, List
from tqdm import tqdm

from src.agent.evolving_profile import EvolvingProfileAgent, EvolvingProfileAgentConfig
from src.solver.base import BaseSolver


class EvolvingProfileSolver(BaseSolver):
    AGENT_CLASS = EvolvingProfileAgent

    def __init__(self, config: EvolvingProfileAgentConfig, memory_cache_dir: str):
        super().__init__(config, memory_cache_dir)
        self.method_name = "EvolvingProfile"

    def create_or_load_memory(self, dialogs: List[Dict]):
        return super()._create_or_load_memory(dialogs, can_thread=False)

    def memory_locomo_conversation(self, conversation: Dict, session_cnt: int):
        pbar = tqdm(
            total=session_cnt,
            desc="Adding LoCoMo sessions to Evolving Profile",
            ascii=True,
            dynamic_ncols=False,
            ncols=80,
        )
        session_idx = 1
        while f"session_{session_idx}" in conversation:
            session_date_time = conversation.get(f"session_{session_idx}_date_time", "")
            session = conversation[f"session_{session_idx}"]
            messages = [
                {
                    "role": "user",
                    "content": f"[{session_date_time}] {turn['speaker']}: {turn['text']}",
                }
                for turn in session
            ]
            self.agent.add_conversation_to_memory(
                messages=messages,
                conversation_idx=f"locomo-s{session_idx}",
            )
            session_idx += 1
            pbar.update(1)
        pbar.close()

    def memory_dialsim_conversation(self, conversation: Dict, session_cnt: int):
        pbar = tqdm(
            total=session_cnt,
            desc="Adding DialSim sessions to Evolving Profile",
            ascii=True,
            dynamic_ncols=False,
            ncols=80,
        )
        session_idx = 1
        while f"session_{session_idx}" in conversation:
            session_date_time = conversation.get(f"session_{session_idx}_date_time", "")
            session = conversation[f"session_{session_idx}"]
            messages = [
                {
                    "role": "user",
                    "content": f"[{session_date_time}] {turn['speaker']}: {turn['text']}",
                }
                for turn in session
            ]
            self.agent.add_conversation_to_memory(
                messages=messages,
                conversation_idx=f"dialsim-s{session_idx}",
            )
            session_idx += 1
            pbar.update(1)
        pbar.close()

    def clear_all_memories(self):
        self.agent.clear_all_memories()
