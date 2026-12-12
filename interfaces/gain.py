"""增益分析页面：RealizedGain 随频率变化的曲线绘制与 CSV 导出。"""

import csv
import os

import numpy as np
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFileDialog, QWidget

from chart_utils import (
    auto_save_chart,
    chart_base_name,
    create_canvas,
    plot_line_colors,
)
from data_processor import DataProcessor
from ui_analysis_gain_interface import Ui_AnalysisGainInterface


class AnalysisGainInterface(QWidget, Ui_AnalysisGainInterface):
    def __init__(self, processor: DataProcessor, parent=None):
        super().__init__(parent=parent)
        self.setupUi(self)
        self.processor = processor

        # 默认勾选 checkBoxTotal
        self.checkBoxTotal.setChecked(True)

        # Matplotlib 画布在首次绘制时才创建（启动阶段不导入 matplotlib）
        self.figure = None
        self.ax = None
        self.canvas = None

        # 初始状态下禁用绘制按钮
        self.plotButton.setEnabled(False)
        self.plotButton.clicked.connect(self.update_plot)
        self.chartContainer.setEnabled(False)
        self.csvButton.setEnabled(False)
        self.csvButton.clicked.connect(self.export_csv)

        # 连接 checkBoxMax 信号
        self.checkBoxMax.stateChanged.connect(self.on_max_checkbox_changed)

    def _ensure_canvas(self):
        """首次绘制时创建画布，避免启动阶段导入 matplotlib"""
        if self.canvas is None:
            self.figure, self.ax, self.canvas = create_canvas(self.chartContainer)
        return self.canvas

    def on_max_checkbox_changed(self, state):
        is_checked = state == Qt.Checked.value or state == Qt.Checked
        self.phiComboBox.setDisabled(is_checked)
        self.thetaComboBox.setDisabled(is_checked)

    def refresh_comboboxes(self):
        """当文件加载后，更新下拉列表、极化选项并启用按钮"""
        if self.processor.phi is not None:
            self.phiComboBox.clear()
            self.phiComboBox.addItems([str(a) for a in self.processor.phi])
            self.thetaComboBox.clear()
            self.thetaComboBox.addItems([str(a) for a in self.processor.theta])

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

    def update_plot(self):
        if self.processor.data_mea_amp is None:
            return

        is_max = self.checkBoxMax.isChecked()
        freqs = self.processor.freq

        if not is_max:
            # 获取选中的索引
            phi_idx = self.phiComboBox.currentIndex()
            theta_idx = self.thetaComboBox.currentIndex()
            if phi_idx < 0 or theta_idx < 0:
                # 下拉框为空（如数据未加载或被清空），中止绘制
                return
            title_suffix = f"(Phi={self.phiComboBox.currentText()}, Theta={self.thetaComboBox.currentText()})"
        else:
            title_suffix = "(Max Gain over all directions)"

        self._ensure_canvas()
        self.ax.clear()
        has_plot = False
        # 读取设置中的线条颜色
        horizontal_color, vertical_color, total_color = plot_line_colors()

        # 极化层索引由文件中的 polar 标签决定，未测量的极化为 None
        amp = self.processor.data_mea_amp
        h_axis = self.processor.polar_index.get("H")
        v_axis = self.processor.polar_index.get("V")

        # 1. 绘制水平极化 (Horizontal/Theta)
        if self.checkBoxHori.isChecked() and h_axis is not None:
            if is_max:
                # data_mea_amp shape: [antenna, polar, freq, theta, phi]
                gain_h = np.max(amp[0, h_axis, :, :, :], axis=(1, 2))
            else:
                gain_h = amp[0, h_axis, :, theta_idx, phi_idx]
            self.ax.plot(
                freqs,
                gain_h,
                label="RealizedGainHorizontal",
                color=horizontal_color,
                linewidth=1.5,
            )
            has_plot = True

        # 2. 绘制垂直极化 (Vertical/Phi)
        if self.checkBoxVert.isChecked() and v_axis is not None:
            if is_max:
                gain_v = np.max(amp[0, v_axis, :, :, :], axis=(1, 2))
            else:
                gain_v = amp[0, v_axis, :, theta_idx, phi_idx]
            self.ax.plot(
                freqs,
                gain_v,
                label="RealizedGainVertical",
                color=vertical_color,
                linewidth=1.5,
                linestyle="-.",
            )
            has_plot = True

        # 3. 绘制总增益 (Total Gain)，需要水平与垂直极化都存在
        if (
            self.checkBoxTotal.isChecked()
            and h_axis is not None
            and v_axis is not None
        ):
            # 自动计算 Total = 10*log10(10^(H/10) + 10^(V/10))
            if is_max:
                h_db = amp[0, h_axis, :, :, :]
                v_db = amp[0, v_axis, :, :, :]
                gain_all_dirs = 10 * np.log10(10 ** (h_db / 10) + 10 ** (v_db / 10))
                gain_total = np.max(gain_all_dirs, axis=(1, 2))
            else:
                h_db = amp[0, h_axis, :, theta_idx, phi_idx]
                v_db = amp[0, v_axis, :, theta_idx, phi_idx]
                gain_total = 10 * np.log10(10 ** (h_db / 10) + 10 ** (v_db / 10))

            self.ax.plot(
                freqs,
                gain_total,
                label="RealizedGainTotal",
                color=total_color,
                linewidth=2.5,
                linestyle="--",
            )
            has_plot = True

        if has_plot:
            self.ax.legend()
            self.chartContainer.setEnabled(True)
            self.csvButton.setEnabled(True)
        else:
            self.chartContainer.setEnabled(False)
            self.csvButton.setEnabled(False)

        self.ax.set_title(f"RealizedGain vs Frequency {title_suffix}")
        self.ax.set_xlim([freqs[0], freqs[-1]])
        self.ax.set_xlabel("Frequency (MHz)")
        self.ax.set_ylabel("RealizedGain (dBi)")
        self.ax.grid(True)
        self.canvas.draw()

        # 按下“绘制图表”后自动导出图片
        if has_plot:
            if is_max:
                name_suffix = "RealizedGain_Max"
            else:
                name_suffix = (
                    f"RealizedGain_Phi{self.phiComboBox.currentText()}"
                    f"_Theta{self.thetaComboBox.currentText()}"
                )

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
                chart_base_name(self.processor, f"{name_suffix}_{series}"),
            )

    def export_csv(self):
        if self.processor.data_mea_amp is None:
            return

        is_max = self.checkBoxMax.isChecked()
        freqs = self.processor.freq

        base_name = ""
        if self.processor.file_path:
            base_name = (
                os.path.splitext(os.path.basename(self.processor.file_path))[0] + "_"
            )

        default_name = f"{base_name}RealizedGain"

        if not is_max:
            phi_idx = self.phiComboBox.currentIndex()
            theta_idx = self.thetaComboBox.currentIndex()
            if phi_idx < 0 or theta_idx < 0:
                # 下拉框为空（如数据未加载或被清空），中止导出
                return
            default_name += f"_Phi{self.phiComboBox.currentText()}_Theta{self.thetaComboBox.currentText()}"
        else:
            default_name += "_Max"

        data_dict = {"Frequency(MHz)": freqs}

        # 极化层索引由文件中的 polar 标签决定，未测量的极化为 None
        amp = self.processor.data_mea_amp
        h_axis = self.processor.polar_index.get("H")
        v_axis = self.processor.polar_index.get("V")

        if self.checkBoxHori.isChecked() and h_axis is not None:
            if is_max:
                gain_h = np.max(amp[0, h_axis, :, :, :], axis=(1, 2))
            else:
                gain_h = amp[0, h_axis, :, theta_idx, phi_idx]
            data_dict["RealizedGainHorizontal(dBi)"] = gain_h
            default_name += "_H"

        if self.checkBoxVert.isChecked() and v_axis is not None:
            if is_max:
                gain_v = np.max(amp[0, v_axis, :, :, :], axis=(1, 2))
            else:
                gain_v = amp[0, v_axis, :, theta_idx, phi_idx]
            data_dict["RealizedGainVertical(dBi)"] = gain_v
            default_name += "_V"

        if (
            self.checkBoxTotal.isChecked()
            and h_axis is not None
            and v_axis is not None
        ):
            if is_max:
                h_db = amp[0, h_axis, :, :, :]
                v_db = amp[0, v_axis, :, :, :]
                gain_all_dirs = 10 * np.log10(10 ** (h_db / 10) + 10 ** (v_db / 10))
                gain_total = np.max(gain_all_dirs, axis=(1, 2))
            else:
                h_db = amp[0, h_axis, :, theta_idx, phi_idx]
                v_db = amp[0, v_axis, :, theta_idx, phi_idx]
                gain_total = 10 * np.log10(10 ** (h_db / 10) + 10 ** (v_db / 10))
            data_dict["RealizedGainTotal(dBi)"] = gain_total
            default_name += "_Tot"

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
                for i in range(len(freqs)):
                    row = [data_dict[k][i] for k in keys]
                    writer.writerow(row)
