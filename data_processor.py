"""EMT/MAT 数据加载：读取数据矩阵与角度轴，并按文件中的 polar 标签建立极化索引。"""

import os

import numpy as np

POLAR_H = "H"
POLAR_V = "V"


class DataProcessor:
    def __init__(self):
        self.raw_data = {}
        self.file_path = ""
        self.data_mea_amp = None
        self.data_mea_phase = None
        self.freq = None
        # 频点下拉文本，加载时只生成一次，供多个页面复用
        self.freq_labels = []
        self.theta = None
        self.phi = None
        self.polar = None
        # 极化标签 -> 数据第二维索引，例如 {"H": 0, "V": 1} 或单极化的 {"V": 0}
        self.polar_index = {}

    def load_mat(self, file_path):
        """加载 .mat 文件并返回基本信息列表"""
        if not os.path.exists(file_path):
            raise FileNotFoundError(f"文件不存在: {file_path}")

        # 仅加载文件时才需要 scipy，避免拖慢程序启动
        import scipy.io

        self.file_path = file_path
        # 加载数据
        self.raw_data = scipy.io.loadmat(file_path)

        info = []
        for key, value in self.raw_data.items():
            if not key.startswith("__"):
                shape = str(value.shape) if hasattr(value, "shape") else "N/A"
                info.append({"name": key, "shape": shape})

        self.data_mea_amp = np.array(self.raw_data["Data_Mea_Amp"])
        self.data_mea_phase = np.array(self.raw_data["Data_Mea_Phase"])
        self.freq = np.array(self.raw_data["Freq"]).flatten().astype(int)
        self.freq_labels = [str(f) for f in self.freq]
        self.theta = np.array(self.raw_data["Theta"]).flatten().astype(int)
        self.phi = np.array(self.raw_data["Phi"]).flatten().astype(int)

        polar_raw = self.raw_data.get("polar")
        self.polar = (
            np.array(polar_raw).flatten().astype(str)
            if polar_raw is not None
            else np.array([], dtype=str)
        )
        self.polar_index = self._build_polar_index(
            self.polar, self.data_mea_amp.shape[1]
        )

        return info

    def has_polar(self, key):
        """该文件是否测量了指定极化（POLAR_H / POLAR_V）"""
        return key in self.polar_index

    @property
    def supports_total(self):
        """只有同时测量了水平与垂直极化，才能计算总增益"""
        return POLAR_H in self.polar_index and POLAR_V in self.polar_index

    @staticmethod
    def _build_polar_index(labels, axis_len):
        """把 polar 中的标签映射到数据第二维索引。

        EMT 文件按测量顺序记录极化：['H', 'V'] 对应两层数据，只测一种时如
        ['V'] 就只有一层数据。所以索引必须由标签决定，不能写死 0 = 水平、
        1 = 垂直。polar 缺失或标签无法识别时，退回 H、V 的固定顺序。
        """
        index = {}
        for axis, label in enumerate(list(labels)[:axis_len]):
            key = str(label).strip().upper()[:1]
            if key in (POLAR_H, POLAR_V) and key not in index:
                index[key] = axis

        if index:
            return index

        for key, axis in ((POLAR_H, 0), (POLAR_V, 1)):
            if axis < axis_len:
                index[key] = axis
        return index
