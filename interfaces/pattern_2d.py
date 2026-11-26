"""2D 方向图页面：极坐标辐射方向图绘制与 CSV 导出。"""

import csv
import os

import matplotlib.pyplot as plt
import numpy as np
from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg as FigureCanvas
from PySide6.QtWidgets import QFileDialog, QVBoxLayout, QWidget

from chart_utils import (
    auto_save_chart,
    chart_base_name,
    plot_line_colors,
    show_export_feedback,
)
from data_processor import DataProcessor
from fast_combo import install_fast_combobox
from ui_analysis_pattern_interface import Ui_AnalysisPatternInterface


class AnalysisPatternInterface(QWidget, Ui_AnalysisPatternInterface):
    def __init__(self, processor: DataProcessor, parent=None):
        super().__init__(parent=parent)
        self.setupUi(self)
        self.processor = processor
        # 频点列表可能很长：给下拉列表装上缓存与批量填充优化
        install_fast_combobox(self.freqComboBox)

        # 1. 初始化 ComboBox 选项
        self.planeComboBox.addItems(
            [
                "Phi = 0°",
                "Phi = 90°",
                "Theta = 90°",
            ]
        )

        # 2. 连接切换信号
        self.planeComboBox.currentIndexChanged.connect(self.on_plane_changed)

        # 3. 设置默认图片
        self.update_schematic("assets/phi0.png")

        # 默认勾选 checkBoxTotal
        self.checkBoxTotal.setChecked(True)

        # 布局 Matplotlib (极坐标)
        self.figure = plt.figure(figsize=(5, 4), dpi=100)
        self.ax = self.figure.add_subplot(111, projection="polar")
        self.canvas = FigureCanvas(self.figure)
        layout = QVBoxLayout(self.chartContainer)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.canvas)

        # 初始状态下禁用绘制按钮
        self.plotButton.setEnabled(False)
        self.plotButton.clicked.connect(self.update_plot)
        self.chartContainer.setEnabled(False)
        self.csvButton.setEnabled(False)
        self.csvButton.clicked.connect(self.export_csv)

    def refresh_comboboxes(self):
        """当文件加载后，更新下拉列表、极化选项并启用按钮"""
        if self.processor.freq is not None:
            self.freqComboBox.setItemsFast(self.processor.freq_labels)
            # 后台分块预建菜单，首次展开下拉时无需等待
            self.freqComboBox.prewarmMenu()
            # 启用绘制按钮
            self.plotButton.setEnabled(True)
        self.apply_polar_options()

    def apply_polar_options(self):
        """按文件中的 polar 标签禁用未测量的极化；单极化时总增益也不可用"""
        has_h = self.processor.has_polar("H")
        has_v = self.processor.has_polar("V")

        self.checkBoxHori.setEnabled(has_h)
        self.checkBoxVert.setEnabled(has_v)
        self.checkBoxTotal.setEnabled(self.processor.supports_total)
        self.checkBoxHori.setToolTip("" if has_h else "该文件未测量水平极化")
        self.checkBoxVert.setToolTip("" if has_v else "该文件未测量垂直极化")
        self.checkBoxTotal.setToolTip(
            ""
            if self.processor.supports_total
            else "该文件只测量了一种极化，无法计算总增益"
        )

        if self.processor.supports_total:
            # 双极化：保持默认只看总增益
            self.checkBoxHori.setChecked(False)
            self.checkBoxVert.setChecked(False)
            self.checkBoxTotal.setChecked(True)
        else:
            # 单极化：只勾选存在数据的那一种
            self.checkBoxHori.setChecked(has_h)
            self.checkBoxVert.setChecked(has_v)
            self.checkBoxTotal.setChecked(False)

    def _plane_data(self, plane_idx, freq_idx):
        """取指定切面上的数据，返回 (角度(度), 水平数据, 垂直数据, 标签后缀)。

        数据索引为 [antenna, polar, freq, theta, phi]，极化层由文件中的 polar
        标签决定，未测量的极化返回 None。切面不存在时抛出 IndexError。
        """
        amp = self.processor.data_mea_amp
        h_axis = self.processor.polar_index.get("H")
        v_axis = self.processor.polar_index.get("V")

        def cut(theta_idx, phi_idx):
            d_h = (
                amp[0, h_axis, freq_idx, theta_idx, phi_idx]
                if h_axis is not None
                else None
            )
            d_v = (
                amp[0, v_axis, freq_idx, theta_idx, phi_idx]
                if v_axis is not None
                else None
            )
            return d_h, d_v

        if plane_idx == 0:  # Phi = 0
            cut_idx = np.where(self.processor.phi == 0)[0][0]
            angles = self.processor.theta
            suffix = "(Phi=0)"
            d_h, d_v = cut(slice(None), cut_idx)
        elif plane_idx == 1:  # Phi = 90
            cut_idx = np.where(self.processor.phi == 90)[0][0]
            angles = self.processor.theta
            suffix = "(Phi=90)"
            d_h, d_v = cut(slice(None), cut_idx)
        else:  # Theta = 90
            theta90 = np.where(self.processor.theta == 90)[0]
            if theta90.size == 0:
                raise IndexError("theta 中没有 90°")
            phi = self.processor.phi
            angles = phi
            d_h, d_v = cut(theta90[0], slice(None))
            suffix = "(Theta=90)"

            # EMT 文件里 phi 常只测 0~180（半圈），只取 theta=90 只能画出半个方向图。
            # 按 3D 图的坐标约定 X=r*sin(theta)*cos(phi)、Y=r*sin(theta)*sin(phi)，
            # (theta=90, phi) 与 (theta=-90, phi) 对应的方位角分别是 phi 与 phi+180，
            # 因此把相对的 theta=-90（或 270°）切面拼上去即可得到完整的 0~360° 圆周。
            if phi.size > 1 and (phi[-1] - phi[0]) < 359:
                opposite = np.where(
                    (self.processor.theta == -90) | (self.processor.theta == 270)
                )[0]
                if opposite.size:
                    h2, v2 = cut(opposite[0], slice(None))
                    second_angles = phi + 180
                    # 两段在 180° 处重合，去掉第二段的起点，避免极坐标出现径向直线
                    if np.isclose(second_angles[0], phi[-1]):
                        second_angles = second_angles[1:]
                        h2 = h2[1:]
                        if v2 is not None:
                            v2 = v2[1:]
                    angles = np.concatenate([phi, second_angles])
                    if d_h is not None:
                        d_h = np.concatenate([d_h, h2])
                    if d_v is not None:
                        d_v = np.concatenate([d_v, v2])

        return angles, d_h, d_v, suffix

    def on_plane_changed(self, index):
        """根据索引切换图片"""
        mapping = {
            0: "assets/phi0.png",
            1: "assets/phi90.png",
            2: "assets/theta90.png",
        }
        image_path = mapping.get(index)
        if image_path:
            self.update_schematic(image_path)

    def update_plot(self):
        if self.processor.data_mea_amp is None:
            return

        freq_idx = self.freqComboBox.currentIndex()
        if freq_idx < 0:
            return
        plane_idx = self.planeComboBox.currentIndex()

        self.ax.clear()
        has_plot = False
        # 读取设置中的线条颜色
        horizontal_color, vertical_color, total_color = plot_line_colors()

        # 根据选中的平面取出角度轴与两种极化的数据
        plane_name = self.planeComboBox.currentText()
        try:
            angles_deg, d_h, d_v, label_suffix = self._plane_data(plane_idx, freq_idx)
        except IndexError:
            # 数据中不存在所选切面（如 phi 中没有 0/90 或 theta 中没有 90），
            # 弹出与导出失败同样的提示并中止绘制
            show_export_feedback(
                self,
                error=f"数据中不存在切面 {plane_name}，无法绘制",
                title="方向图绘制失败",
            )
            self.canvas.draw()  # ax 已被 clear，重绘以刷新画布
            return

        angles = np.radians(angles_deg)

        # 绘制
        if self.checkBoxHori.isChecked() and d_h is not None:
            self.ax.plot(
                angles,
                d_h,
                label=f"RealizedGainH {label_suffix}",
                color=horizontal_color,
                linewidth=1.5,
            )
            has_plot = True

        if self.checkBoxVert.isChecked() and d_v is not None:
            self.ax.plot(
                angles,
                d_v,
                label=f"RealizedGainV {label_suffix}",
                color=vertical_color,
                linewidth=1.5,
                linestyle="-.",
            )
            has_plot = True

        if self.checkBoxTotal.isChecked() and d_h is not None and d_v is not None:
            gain_total = 10 * np.log10(10 ** (d_h / 10) + 10 ** (d_v / 10))
            self.ax.plot(
                angles,
                gain_total,
                label=f"RealizedGainTotal {label_suffix}",
                color=total_color,
                linewidth=2.5,
                linestyle="--",
            )
            has_plot = True

        if has_plot:
            self.ax.legend(loc="upper right", bbox_to_anchor=(1.3, 1.1))
            self.chartContainer.setEnabled(True)
            self.csvButton.setEnabled(True)
        else:
            self.chartContainer.setEnabled(False)
            self.csvButton.setEnabled(False)

        self.ax.set_theta_zero_location("N")  # 0度向上
        self.ax.set_theta_direction(-1)  # 顺时针
        self.ax.set_title(f"Radiation Pattern at {self.freqComboBox.currentText()} MHz")
        self.canvas.draw()

        # 按下“绘制图表”后自动导出图片
        if has_plot:
            freq = self.processor.freq[freq_idx]
            plane_tag = ("Phi0", "Phi90", "Theta90")[plane_idx]
            series = "".join(
                tag
                for tag, checked in (
                    ("H", self.checkBoxHori.isChecked()),
                    ("V", self.checkBoxVert.isChecked()),
                    ("Tot", self.checkBoxTotal.isChecked()),
                )
                if checked
            )
            auto_save_chart(
                self,
                self.figure,
                chart_base_name(
                    self.processor, f"Pattern_{freq}MHz_{plane_tag}_{series}"
                ),
            )

    def update_schematic(self, path):
        """更新 ImageLabel 的图片"""
        # ImageLabel 会自动处理圆角和缩放
        self.schematicLabel.setImage(path)
        # 如果需要固定大小不拉伸，可以设置
        self.schematicLabel.setFixedSize(150, 150)

    def export_csv(self):
        if self.processor.data_mea_amp is None:
            return

        freq_idx = self.freqComboBox.currentIndex()
        if freq_idx < 0:
            return
        freq = self.processor.freq[freq_idx]
        plane_idx = self.planeComboBox.currentIndex()

        base_name = ""
        if self.processor.file_path:
            base_name = (
                os.path.splitext(os.path.basename(self.processor.file_path))[0] + "_"
            )

        default_name = f"{base_name}Pattern_{freq}MHz"

        plane_name = self.planeComboBox.currentText()
        try:
            angles_deg, d_h, d_v, suffix = self._plane_data(plane_idx, freq_idx)
        except IndexError:
            # 数据中不存在所选切面，弹出与导出失败同样的提示并中止导出
            show_export_feedback(
                self,
                error=f"数据中不存在切面 {plane_name}，无法导出",
                title="方向图导出失败",
            )
            return

        default_name += "_" + suffix.strip("()").replace("=", "")
        angle_col = "Phi(deg)" if plane_idx == 2 else "Theta(deg)"

        data_dict = {angle_col: angles_deg}

        if self.checkBoxHori.isChecked() and d_h is not None:
            default_name += "_H"
            data_dict["RealizedGainHorizontal(dBi)"] = d_h
        if self.checkBoxVert.isChecked() and d_v is not None:
            default_name += "_V"
            data_dict["RealizedGainVertical(dBi)"] = d_v
        if self.checkBoxTotal.isChecked() and d_h is not None and d_v is not None:
            default_name += "_Tot"
            gain_total = 10 * np.log10(10 ** (d_h / 10) + 10 ** (d_v / 10))
            data_dict["RealizedGainTotal(dBi)"] = gain_total

        default_name += ".csv"

        base_dir = (
            os.path.dirname(self.processor.file_path)
            if self.processor.file_path
            else ""
        )
        default_path = os.path.join(base_dir, default_name)

        file_path, _ = QFileDialog.getSaveFileName(
            self, "Export CSV", default_path, "CSV Files (*.csv)"
        )
        if file_path:
            keys = list(data_dict.keys())
            with open(file_path, "w", newline="", encoding="utf-8") as f:
                writer = csv.writer(f)
                writer.writerow(keys)
                for i in range(len(angles_deg)):
                    row = [data_dict[k][i] for k in keys]
                    writer.writerow(row)
