import {useEffect, useRef, useState} from 'react';
import {useEscapeDismissal} from './useEscapeDismissal';
import {useLocation, useNavigate, useParams} from 'react-router-dom';
import type {CommandItem} from '../components/Editor/SlashMenu';
import {AttachmentItem, Category, ParentArticleItem} from '../components/Editor/EditorMetaBar';
import {getSprout, saveSproutArticle} from '../api/sprout';
import {createArticle, getArticleDetail, getArticles, updateArticle} from '../api/article';
import {createCategory, getCategoryList} from '../api/category';
import {useToast} from '../components/common/ToastProvider';
import {uploadResource} from '../api/resources';
import {useArticleIllustrationGeneration} from './useArticleIllustrationGeneration';
import {insertArticleIllustration, resolveIllustrationInsertionIndex} from './editor/articleIllustrationInsertion';
import type {ImageGenerationRequestOptions} from '../types/api/prompt';
import {AIConfigError, continueWritingWithAI, generateTagsWithAI, generateTitleWithAI, polishArticleWithAI} from '../api/ai';
import {
    createVideoEmbedMarkup,
    getCommandsWithIcons,
    getLineEndIndex,
    getLineStartIndex,
    isPreviewShortcut,
    mapEditorCategory,
    MAX_ATTACHMENT_SIZE,
    MAX_IMAGE_SIZE,
} from './editor/editorConfig';
import type {ArticleCreationSource} from '../types/api/article';
import type {ArticleTemplate} from '../utils/articleTemplates';

export const useEditor = () => {
    // Refs
    const textareaRef = useRef<HTMLTextAreaElement>(null);
    const fileInputRef = useRef<HTMLInputElement>(null);
    const attachmentInputRef = useRef<HTMLInputElement>(null);
    const articleLoadRequestRef = useRef(0);
    const parentArticlesRequestRef = useRef(0);
    const [isGeneratingTags, setIsGeneratingTags] = useState(false);
    const [isGeneratingTitle, setIsGeneratingTitle] = useState(false);
    const [isPolishing, setIsPolishing] = useState(false);
    // 新增：AI润色确认弹窗状态
    const [isPolishConfirmOpen, setIsPolishConfirmOpen] = useState(false);

    // Router
    const navigate = useNavigate();
    const location = useLocation();
    const params = useParams();

    // 获取文章ID（编辑模式）
    const articleId = params.docId;
    const sproutId = new URLSearchParams(location.search).get('sproutId');

    // 获取collId
    const getCollId = () => {
        // 首先尝试从搜索参数中获取
        const searchParams = new URLSearchParams(location.search);
        const collId = searchParams.get('collId');
        if (collId) return collId;

        // 然后尝试从路径参数中获取 (编辑模式下的路径可能包含collId)
        const pathParts = location.pathname.split('/');
        const collIndex = pathParts.indexOf('coll');
        if (collIndex !== -1 && collIndex + 1 < pathParts.length) {
            return pathParts[collIndex + 1];
        }

        return null;
    };

    // State: Content
    const [title, setTitle] = useState("未命名文档");
    const [content, setContent] = useState('');
    const [creationSource, setCreationSource] = useState<ArticleCreationSource>();
    const [contentFormat, setContentFormat] = useState<'markdown' | 'html' | null>(null);
    const [articleAuthor, setArticleAuthor] = useState('');
    const [templateChosen, setTemplateChosen] = useState(false);
    const [sproutLoading, setSproutLoading] = useState(Boolean(sproutId));

    // Toast
    const toast = useToast();
    const articleIllustrationGeneration = useArticleIllustrationGeneration();
    const pendingIllustrationInsertionRef = useRef<{content: string; start: number; end: number} | null>(null);

    // State: Meta
    const [categories, setCategories] = useState<Category[]>([]);
    const [loadingCategories, setLoadingCategories] = useState<boolean>(true);
    const [category, setCategory] = useState<Category | null>(null);
    const [parentArticles, setParentArticles] = useState<ParentArticleItem[]>([{
        id: 'root',
        title: '无 (作为顶级文章)'
    }]);
    const [loadingParentArticles, setLoadingParentArticles] = useState<boolean>(true);
    const [parentArticle, setParentArticle] = useState<ParentArticleItem | null>({
        id: 'root',
        title: '无 (作为顶级文章)'
    });
    const [tags, setTags] = useState<string[]>([]);
    const [attachments, setAttachments] = useState<AttachmentItem[]>([]);

    // State: UI
    const [isSaving, setIsSaving] = useState(false);
    const [isUploadingAttachment, setIsUploadingAttachment] = useState(false);
    const [isPreviewMode, setIsPreviewMode] = useState(false);
    const [isImageLinkModalOpen, setIsImageLinkModalOpen] = useState(false);
    const [isResourceImagePickerOpen, setIsResourceImagePickerOpen] = useState(false);
    const [isVideoLinkModalOpen, setIsVideoLinkModalOpen] = useState(false);
    const [showAiLineHint, setShowAiLineHint] = useState(false);
    const [aiLineHintPosition, setAiLineHintPosition] = useState({top: 0, left: 0});
    const [isAiContinueOpen, setIsAiContinueOpen] = useState(false);
    const [aiContinuePosition, setAiContinuePosition] = useState({top: 0, left: 0});
    const [aiContinuePrompt, setAiContinuePrompt] = useState('');
    const [aiContinueInsertPosition, setAiContinueInsertPosition] = useState(0);
    const [isAiContinuing, setIsAiContinuing] = useState(false);

    // State: Slash Menu
    const [showMenu, setShowMenu] = useState(false);
    const [menuPosition, setMenuPosition] = useState({top: 0, left: 0});
    const [searchQuery, setSearchQuery] = useState('');
    const [selectedIndex, setSelectedIndex] = useState(0);
    const [slashIndex, setSlashIndex] = useState(-1);
    // 保存使用斜杠命令上传图片时的插入位置
    const [imageInsertPosition, setImageInsertPosition] = useState<number | null>(null);
    // 保存使用斜杠命令打开链接弹窗时的插入位置，避免弹窗抢焦点后丢失光标
    const [linkInsertPosition, setLinkInsertPosition] = useState<number | null>(null);

    const commands = getCommandsWithIcons().filter(cmd =>
        cmd.label.toLowerCase().includes(searchQuery.toLowerCase()) ||
        cmd.id.includes(searchQuery.toLowerCase())
    );

    // --- 新增 State: 气泡菜单 ---
    const [showBubbleMenu, setShowBubbleMenu] = useState(false);
    const [bubbleMenuPosition, setBubbleMenuPosition] = useState({top: 0, left: 0});

    // --- Helpers ---

    const isCursorAtLineStart = () => {
        const textarea = textareaRef.current;
        if (!textarea || textarea.selectionStart !== textarea.selectionEnd) return false;
        return textarea.selectionStart === getLineStartIndex(textarea.value, textarea.selectionStart);
    };

    const isCurrentLineBlank = () => {
        const textarea = textareaRef.current;
        if (!textarea || textarea.selectionStart !== textarea.selectionEnd) return false;
        const lineStart = getLineStartIndex(textarea.value, textarea.selectionStart);
        const lineEnd = getLineEndIndex(textarea.value, textarea.selectionStart);
        return textarea.value.slice(lineStart, lineEnd).trim().length === 0;
    };

    // 增加 index 参数，允许计算任意位置的坐标（默认是当前光标）
    const getCaretCoordinates = (index: number | null = null) => {
        const textarea = textareaRef.current;
        if (!textarea) return {top: 0, left: 0};

        // 如果未传入 index，则使用当前光标位置
        const cursorPos = index !== null ? index : textarea.selectionStart;

        const div = document.createElement('div');
        const style = window.getComputedStyle(textarea);
        Array.from(style).forEach(prop => div.style[prop as any] = style.getPropertyValue(prop));
        div.style.position = 'absolute';
        div.style.visibility = 'hidden';
        div.style.whiteSpace = 'pre-wrap';
        div.style.width = style.width;

        // 截取到目标位置的文本
        div.textContent = textarea.value.substring(0, cursorPos);

        const span = document.createElement('span');
        span.textContent = '|'; // 模拟光标字符
        div.appendChild(span);
        document.body.appendChild(div);

        const {offsetLeft, offsetTop} = span;
        const rect = textarea.getBoundingClientRect();
        document.body.removeChild(div);

        // 计算绝对坐标
        let top = rect.top + offsetTop - textarea.scrollTop;
        let left = rect.left + offsetLeft - textarea.scrollLeft;

        return {top, left};
    };

    const updateAiLineHint = () => {
        const textarea = textareaRef.current;
        if (!textarea || showMenu || isAiContinueOpen || isPolishing || !textarea.value) {
            setShowAiLineHint(false);
            return;
        }

        if (!isCursorAtLineStart() || !isCurrentLineBlank()) {
            setShowAiLineHint(false);
            return;
        }

        const coords = getCaretCoordinates();
        setAiLineHintPosition({
            top: coords.top,
            left: coords.left + 2
        });
        setShowAiLineHint(true);
    };

    // --- 新增：处理选区变化 ---
    // 在 onSelect, onKeyUp, onMouseUp 时触发
    const handleSelectionChange = () => {
        const textarea = textareaRef.current;
        if (!textarea) return;

        const {selectionStart, selectionEnd} = textarea;
        updateAiLineHint();

        // 如果没有选中文本，或者正在显示 Slash 菜单，则隐藏气泡菜单
        if (selectionStart === selectionEnd || showMenu) {
            setShowBubbleMenu(false);
            return;
        }

        // 计算选区结束位置的坐标，作为菜单显示位置
        // 为了体验更好，我们取 selectionEnd（选区尾部）或者计算选区中心（比较复杂，这里先用尾部优化）
        // 优化：计算选区中心大概位置。这里简单实现为选区结尾位置上方。
        const coords = getCaretCoordinates(selectionEnd);

        // 稍微向上偏移，留出菜单高度空间
        setBubbleMenuPosition({
            top: coords.top,
            left: coords.left
        });
        setShowBubbleMenu(true);
    };

    // --- 新增：应用格式 ---
    const applyFormat = (type: string) => {
        const textarea = textareaRef.current;
        if (!textarea) return;

        const start = textarea.selectionStart;
        const end = textarea.selectionEnd;
        const selectedText = content.substring(start, end);
        let formattedText = selectedText;

        switch (type) {
            case 'bold':
                formattedText = `**${selectedText}**`;
                break;
            case 'italic':
                formattedText = `*${selectedText}*`;
                break;
            case 'strike':
                formattedText = `~~${selectedText}~~`;
                break;
            case 'code':
                formattedText = `\`${selectedText}\``;
                break;
            // --------- 修改这里：匹配你 useArticle.ts 中的正则 ---------
            case 'underline':
                // 对应正则：/\+\+(.*?)\+\+/ -> custom-underline-red
                formattedText = `++${selectedText}++`;
                break;
            case 'wave':
                // 对应正则：/\^\^(.*?)\^\^/ -> custom-underline-wavy
                formattedText = `^^${selectedText}^^`;
                break;
            case 'watercolor':
                // 对应正则：/==(.*?)==/ -> custom-watercolor
                formattedText = `==${selectedText}==`;
                break;
            // --------------------------------------------------------
        }

        // 执行替换
        const newContent = content.substring(0, start) + formattedText + content.substring(end);
        setContent(newContent);
        setShowAiLineHint(false);

        // 恢复焦点并保持选中
        setTimeout(() => {
            textarea.focus();
            const newEnd = start + formattedText.length;
            textarea.setSelectionRange(newEnd, newEnd);
            setShowBubbleMenu(false); // 应用后隐藏菜单
        }, 0);
    };

    const openIllustrationSettingsForSelection = async () => {
        const textarea = textareaRef.current;
        if (!textarea || articleIllustrationGeneration.status !== 'idle') return;

        const start = textarea.selectionStart;
        const end = textarea.selectionEnd;
        const sourceContent = textarea.value;
        const selectedText = sourceContent.slice(start, end).trim();
        if (!selectedText) {
            toast.error('请先选中需要配图的文章内容');
            return;
        }

        setShowBubbleMenu(false);
        pendingIllustrationInsertionRef.current = {content: sourceContent, start, end};
        const settingsLoaded = await articleIllustrationGeneration.openSettings(selectedText);
        if (!settingsLoaded) pendingIllustrationInsertionRef.current = null;
    };

    const generateIllustrationForSelection = async (options: ImageGenerationRequestOptions) => {
        const insertion = pendingIllustrationInsertionRef.current;
        if (!insertion || articleIllustrationGeneration.status !== 'idle') return;

        const asset = await articleIllustrationGeneration.generate(options);
        pendingIllustrationInsertionRef.current = null;
        if (!asset) return;

        setContent(currentContent => {
            const insertionIndex = resolveIllustrationInsertionIndex(currentContent, insertion);
            return insertArticleIllustration(currentContent, insertionIndex, asset.imageUrl);
        });
    };

    const insertTextAtCursor = (text: string, cursorOffset = 0) => {
        const textarea = textareaRef.current;
        if (!textarea) return;
        const start = textarea.selectionStart;
        const end = textarea.selectionEnd;
        const scrollTop = textarea.scrollTop;
        const newContent = content.substring(0, start) + text + content.substring(end);
        setContent(newContent);
        setTimeout(() => {
            textarea.focus();
            const newPos = start + text.length + cursorOffset;
            textarea.setSelectionRange(newPos, newPos);
            textarea.scrollTop = scrollTop;
            updateAiLineHint();
        }, 0);
    };

    const insertTextAtPosition = (text: string, position: number, cursorOffset = 0) => {
        const textarea = textareaRef.current;
        const insertPosition = Math.max(0, Math.min(position, content.length));
        const scrollTop = textarea?.scrollTop ?? 0;
        const newContent = content.substring(0, insertPosition) + text + content.substring(insertPosition);
        setContent(newContent);
        setTimeout(() => {
            if (!textarea) return;
            textarea.focus();
            const newPos = insertPosition + text.length + cursorOffset;
            textarea.setSelectionRange(newPos, newPos);
            textarea.scrollTop = scrollTop;
            updateAiLineHint();
        }, 0);
    };

    // --- Actions ---
    useEffect(() => {
        if (!sproutId || articleId) return;
        let disposed = false;
        setSproutLoading(true);
        getSprout(sproutId).then(row => {
            if (disposed) return;
            if (row.status !== 'ready' || row.result.kind !== 'article') throw new Error('发芽结果不是可编辑的文章');
            if (row.articleId) {navigate(`/editor/${row.articleId}`, {replace: true}); return;}
            setTitle(row.result.title || '未命名文档');
            setContent(row.result.body || '');
            setTemplateChosen(true);
        }).catch((e: Error) => {if (!disposed) toast.error(e.message);})
          .finally(() => {if (!disposed) setSproutLoading(false);});
        return () => {disposed = true;};
    }, [sproutId, articleId, navigate, toast]);

    const handleSave = async () => {
        if (sproutLoading) return;
        setIsSaving(true);
        try {
            // 总是传递实际的分类ID，包括未分类（'uncategorized'）
            const categoryIdToSave = category?.id;
            const parentIdToSave = parentArticle?.id === 'root' ? '' : parentArticle?.id;

            if (articleId) {
                // 更新现有文章 - 不需要文集ID
                const articleData = {
                    title,
                    content,
                    parentId: parentIdToSave,
                    categoryId: categoryIdToSave,
                    tags: tags.length > 0 ? tags : ['笔记'], // 默认为['笔记']，如果用户未添加任何标签
                    assets: attachments.map(att => att.id) // 传递附件ID数组
                };

                await updateArticle(articleId, articleData);
                toast.success("文章更新成功！");
                // 保持在编辑页面，可以更新本地状态
                // 可以选择重新加载文章详情以保持数据同步
            } else {
                // 创建新文章 - 需要文集ID
                const collId = getCollId();
                if (!collId) {
                    toast.error("请选择文集！");
                    setIsSaving(false);
                    return;
                }

                const articleData = {
                    title,
                    content,
                    collId,
                    parentId: parentIdToSave,
                    categoryId: categoryIdToSave,
                    tags: tags.length > 0 ? tags : ['笔记'], // 默认为['笔记']，如果用户未添加任何标签
                    assets: attachments.map(att => att.id) // 传递附件ID数组
                };

                const result = sproutId ? await saveSproutArticle(sproutId, articleData) : await createArticle(articleData);
                toast.success("文章创建成功！");
                // 跳转到文章详情页
                navigate(`/article/${collId}/${result.articleId}`);
            }
        } catch (error) {
            console.error("保存文章失败:", error);
            const err = error as Error;
            toast.error(err.message || '保存文章失败');
        } finally {
            setIsSaving(false);
        }
    };

    const handleTogglePreview = () => setIsPreviewMode(prev => !prev);

    const handleAddTag = (tag: string) => {
        if (!tags.includes(tag)) setTags([...tags, tag]);
    };

    const handleRemoveTag = (tagToRemove: string) => {
        setTags(tags.filter(tag => tag !== tagToRemove));
    };

    // 生成唯一占位符
    const generateUniquePlaceholder = () => {
        return `![上传中... ${Date.now()}${Math.random().toString(36).substr(2, 9)}]()`;
    };

    // --- File Handling ---
    const handleImageChange = async (e: React.ChangeEvent<HTMLInputElement>) => {
        const file = e.target.files?.[0];
        if (!file) return;
        if (file.size > MAX_IMAGE_SIZE) {
            toast.error("图片大小不能超过 5MB");
            return;
        }

        // Generate unique placeholder
        const placeholder = generateUniquePlaceholder();

        // Check if this is from slash command
        if (imageInsertPosition !== null) {
            // 修改 2：简化逻辑，直接在记录的位置插入占位符
            // 因为 content 中的命令文本已经在 executeCommand 中被移除了，这里不需要再处理 residue
            setContent(prev => {
                return prev.substring(0, imageInsertPosition) + placeholder + prev.substring(imageInsertPosition);
            });
            // Reset the insert position
            setImageInsertPosition(null);
        } else {
            // Normal image upload, insert at cursor position
            insertTextAtCursor(placeholder);
        }

        try {
            const response = await uploadResource(file);
            // Replace placeholder with actual image link
            setContent(prev => prev.replace(placeholder, `![${file.name}](/api/resource/view/${response.id})`));
        } catch (error) {
            console.error('上传图片失败:', error);
            const err = error as Error;
            toast.error(err.message || '上传失败')
            // Remove placeholder on error
            setContent(prev => prev.replace(placeholder, ''));
        }
        if (fileInputRef.current) fileInputRef.current.value = '';
    };

    const handleAttachmentChange = async (e: React.ChangeEvent<HTMLInputElement>) => {
        const files = e.target.files;
        if (!files?.length) return;

        for (let i = 0; i < files.length; i++) {
            if (files[i].size > MAX_ATTACHMENT_SIZE) {
                toast.error(`文件 ${files[i].name} 超过 10MB`);
                return;
            }
        }

        setIsUploadingAttachment(true);
        const newAtts: AttachmentItem[] = [];
        for (let i = 0; i < files.length; i++) {
            try {
                const response = await uploadResource(files[i], 'attachment');
                newAtts.push({
                    id: response.id,
                    name: files[i].name,
                    size: files[i].size,
                    type: files[i].name.split('.').pop()?.toUpperCase() || 'FILE',
                    url: `/api/resource/download/${response.id}`
                });
            } catch {
                toast.error("上传失败");
            }
        }
        setAttachments(prev => [...prev, ...newAtts]);
        setIsUploadingAttachment(false);
        if (attachmentInputRef.current) attachmentInputRef.current.value = '';
    };

    const handlePaste = (e: React.ClipboardEvent<HTMLTextAreaElement>) => {
        const items = e.clipboardData.items;
        for (let i = 0; i < items.length; i++) {
            if (items[i].type.indexOf('image') !== -1) {
                e.preventDefault();
                const file = items[i].getAsFile();
                if (file) {
                    // Reuse image upload logic but tricky without event, simulate it
                    const placeholder = generateUniquePlaceholder();
                    // Simplified paste logic for brevity
                    insertTextAtCursor(placeholder);
                    uploadResource(file).then(response => setContent(prev => prev.replace(placeholder, `![image](/api/resource/view/${response.id})`)));
                }
                return;
            }
        }
    };

    // --- Command Handling ---
    const executeCommand = (cmd: CommandItem) => {
        if (cmd.id === 'image') {
            // 修改 1：在打开文件选择框前，先从 content 中移除斜杠命令文本
            const textarea = textareaRef.current;
            if (textarea) {
                const beforeSlash = content.substring(0, slashIndex);
                const afterCursor = content.substring(textarea.selectionEnd);
                const newContent = beforeSlash + afterCursor;
                setContent(newContent);
            }

            // 保存斜杠命令位置（即现在的插入点）
            setImageInsertPosition(slashIndex);

            // 触发文件选择
            fileInputRef.current?.click();
            closeMenu();

            // 设置超时，防止用户取消选择后状态不一致
            setTimeout(() => {
                setImageInsertPosition(null);
            }, 5000); // 5秒后重置
            return;
        }
        if (cmd.id === 'imageLink') {
            const textarea = textareaRef.current;
            if (!textarea) return;
            const insertPosition = slashIndex;
            const selectionEnd = textarea.selectionEnd;
            closeMenu();
            setContent(prev => prev.substring(0, insertPosition) + prev.substring(selectionEnd));
            setLinkInsertPosition(insertPosition);
            setIsImageLinkModalOpen(true);
            return;
        }
        if (cmd.id === 'resourceImage') {
            const textarea = textareaRef.current;
            if (!textarea) return;
            const insertPosition = slashIndex;
            const selectionEnd = textarea.selectionEnd;
            closeMenu();
            setContent(prev => prev.substring(0, insertPosition) + prev.substring(selectionEnd));
            setLinkInsertPosition(insertPosition);
            setIsResourceImagePickerOpen(true);
            return;
        }
        if (cmd.id === 'video') {
            const textarea = textareaRef.current;
            if (!textarea) return;
            const insertPosition = slashIndex;
            const selectionEnd = textarea.selectionEnd;
            closeMenu();
            setContent(prev => prev.substring(0, insertPosition) + prev.substring(selectionEnd));
            setLinkInsertPosition(insertPosition);
            setIsVideoLinkModalOpen(true);
            return;
        }

        const textarea = textareaRef.current;
        if (!textarea) return;

        const beforeSlash = content.substring(0, slashIndex);
        const afterCursor = content.substring(textarea.selectionEnd);
        const newContent = beforeSlash + cmd.value + afterCursor;

        setContent(newContent);
        closeMenu();

        const newCursor = beforeSlash.length + cmd.value.length + (cmd.cursorOffset || 0);
        setTimeout(() => {
            textarea.focus();
            textarea.setSelectionRange(newCursor, newCursor);
        }, 0);
    };

    const closeMenu = () => {
        setShowMenu(false);
        setSlashIndex(-1);
        setSearchQuery('');
    };
    useEscapeDismissal(showMenu, closeMenu);

    const handleImageLinkConfirm = (url: string, altText: string) => {
        const imageMarkdown = `![${altText || '图片'}](${url})`;
        if (linkInsertPosition !== null) {
            insertTextAtPosition(imageMarkdown, linkInsertPosition);
            setLinkInsertPosition(null);
        } else {
            insertTextAtCursor(imageMarkdown);
        }
        setIsImageLinkModalOpen(false);
    };

    const handleImageLinkCancel = () => {
        setLinkInsertPosition(null);
        setIsImageLinkModalOpen(false);
    };

    const handleResourceImageSelect = (resourceId: string) => {
        const markdown = `![资源库图片](/api/resource/view/${resourceId})`;
        if (linkInsertPosition !== null) {
            insertTextAtPosition(markdown, linkInsertPosition);
        } else {
            insertTextAtCursor(markdown);
        }
        setLinkInsertPosition(null);
        setIsResourceImagePickerOpen(false);
    };

    const handleResourceImagePickerClose = () => {
        setLinkInsertPosition(null);
        setIsResourceImagePickerOpen(false);
    };

    const handleVideoLinkConfirm = (url: string) => {
        const videoHtml = createVideoEmbedMarkup(url);
        if (linkInsertPosition !== null) {
            insertTextAtPosition(videoHtml, linkInsertPosition);
            setLinkInsertPosition(null);
        } else {
            insertTextAtCursor(videoHtml);
        }
        setIsVideoLinkModalOpen(false);
    };

    const handleVideoLinkCancel = () => {
        setLinkInsertPosition(null);
        setIsVideoLinkModalOpen(false);
    };

    const applyArticleTemplate = (template: ArticleTemplate) => {
        setContent(template.content);
        setTemplateChosen(true);
        setTimeout(() => {
            const textarea = textareaRef.current;
            if (!textarea) return;
            textarea.focus();
            textarea.setSelectionRange(0, 0);
        }, 0);
    };

    const handleTextChange = (e: React.ChangeEvent<HTMLTextAreaElement>) => {
        const val = e.target.value;
        const pos = e.target.selectionStart;
        setContent(val);
        if (!articleId && !templateChosen) setTemplateChosen(true);
        setShowAiLineHint(false);

        if (showMenu) {
            if (pos <= slashIndex) {
                closeMenu();
                return;
            }
            const query = val.substring(slashIndex + 1, pos);
            if (query.includes(' ') || query.includes('\n')) closeMenu();
            else {
                setSearchQuery(query);
                setSelectedIndex(0);
            }
            setTimeout(updateAiLineHint, 0);
            return;
        }

        // 输入文字时隐藏气泡
        setShowBubbleMenu(false);

        if (val.charAt(pos - 1) === '/' && (!val.charAt(pos - 2) || /\s/.test(val.charAt(pos - 2)))) {
            const coords = getCaretCoordinates();
            setMenuPosition(coords);
            setSlashIndex(pos - 1);
            setShowMenu(true);
            setSelectedIndex(0);
        }
        setTimeout(updateAiLineHint, 0);
    };

    const handleKeyDown = (e: React.KeyboardEvent<HTMLTextAreaElement>) => {
        if (isPreviewShortcut(e)) {
            e.preventDefault();
            e.stopPropagation();
            handleTogglePreview();
            return;
        }
        if (!showMenu && e.key === ' ' && !e.metaKey && !e.ctrlKey && !e.altKey && !e.shiftKey && isCursorAtLineStart() && isCurrentLineBlank()) {
            const coords = getCaretCoordinates();
            const textarea = textareaRef.current;
            e.preventDefault();
            setShowAiLineHint(false);
            setAiContinuePrompt('');
            setAiContinueInsertPosition(textarea?.selectionStart || 0);
            setAiContinuePosition({
                top: coords.top + 30,
                left: Math.max(16, Math.min(coords.left, window.innerWidth - 720))
            });
            setIsAiContinueOpen(true);
            return;
        }
        if (!showMenu) return;

        if (e.key === 'ArrowDown') {
            e.preventDefault();
            setSelectedIndex(prev => (prev + 1) % commands.length);
        } else if (e.key === 'ArrowUp') {
            e.preventDefault();
            setSelectedIndex(prev => (prev - 1 + commands.length) % commands.length);
        } else if (e.key === 'Enter') {
            e.preventDefault();
            executeCommand(commands[selectedIndex]);
        } else if (e.key === 'Escape') {
            e.preventDefault();
            e.stopPropagation();
            closeMenu();
        }
    };

    const closeAiContinue = () => {
        setIsAiContinueOpen(false);
        setAiContinuePrompt('');
        setIsAiContinuing(false);
        setTimeout(() => {
            textareaRef.current?.focus();
            updateAiLineHint();
        }, 0);
    };

    const submitAiContinue = async () => {
        if (isAiContinuing) return;

        setIsAiContinuing(true);
        try {
            const generatedText = await continueWritingWithAI(content, aiContinuePrompt.trim());
            if (!generatedText.trim()) {
                toast.error('AI 没有返回可插入内容');
                return;
            }

            const prefix = aiContinueInsertPosition > 0 && content[aiContinueInsertPosition - 1] !== '\n' ? '\n' : '';
            const nextText = `${prefix}${generatedText.trim()}`;
            const newContent = content.slice(0, aiContinueInsertPosition) + nextText + content.slice(aiContinueInsertPosition);
            setContent(newContent);
            setIsAiContinueOpen(false);
            setAiContinuePrompt('');

            setTimeout(() => {
                const textarea = textareaRef.current;
                if (!textarea) return;
                const nextCursor = aiContinueInsertPosition + nextText.length;
                textarea.focus();
                textarea.setSelectionRange(nextCursor, nextCursor);
                updateAiLineHint();
            }, 0);
        } catch (error) {
            if (error instanceof AIConfigError) {
                toast.error(error.message);
            } else {
                toast.error('AI 续写失败');
            }
        } finally {
            setIsAiContinuing(false);
        }
    };

    // Load article detail if editing existing article
    useEffect(() => {
        const requestId = ++articleLoadRequestRef.current;
        const loadArticleDetail = async () => {
            if (!articleId) return; // 如果没有文章ID，说明是新建文章

            try {
                const articleDetail = await getArticleDetail(articleId);
                if (requestId !== articleLoadRequestRef.current) return;
                if (articleDetail.contentFormat === 'html') {
                    navigate(`/article/${articleDetail.collId}/${articleDetail.articleId}`, {replace: true});
                    return;
                }
                setCreationSource(articleDetail.creationSource);
                setContentFormat(articleDetail.contentFormat || 'markdown');
                setArticleAuthor(articleDetail.author);

                // 设置文章内容
                setTitle(articleDetail.title);
                setContent(articleDetail.content);

                // 设置分类
                if (articleDetail.categoryDetail) {
                    const articleCategory = {
                        id: articleDetail.categoryDetail.categoryId,
                        name: articleDetail.categoryDetail.name,
                        color: articleDetail.categoryDetail.categoryId === 'uncategorized' ? 'bg-slate-400' : 'bg-blue-600'
                    };
                    setCategory(articleCategory);
                }

                // 设置标签
                if (articleDetail.tagDetails && articleDetail.tagDetails.length > 0) {
                    const tagNames = articleDetail.tagDetails.map(tag => tag.name);
                    setTags(tagNames);
                }

                // 设置附件
                if (articleDetail.attachments && articleDetail.attachments.length > 0) {
                    const mappedAttachments = articleDetail.attachments.map(att => ({
                        id: att.id,
                        name: att.name,
                        size: att.size || 0,
                        type: att.type || 'FILE',
                        url: att.url
                    }));
                    setAttachments(mappedAttachments);
                }

                // 设置父级文章
                if (articleDetail.parentDetail) {
                    const parentArticleData = {
                        id: articleDetail.parentDetail.articleId,
                        title: articleDetail.parentDetail.title
                    };
                    setParentArticle(parentArticleData);

                    // 将父级文章添加到列表中，确保它在下拉框中显示
                    setParentArticles(prev => {
                        const exists = prev.some(item => item.id === parentArticleData.id);
                        if (!exists) {
                            return [parentArticleData, ...prev];
                        }
                        return prev;
                    });
                }

                // 根据文章的文集ID加载父级文章列表
                if (articleDetail.collId) {
                    loadParentArticlesByCollId(articleDetail.collId);
                }

            } catch (error) {
                if (requestId !== articleLoadRequestRef.current) return;
                console.error('加载文章详情失败:', error);
                toast.error('加载文章详情失败');
            }
        };

        loadArticleDetail();
        return () => {
            if (requestId === articleLoadRequestRef.current) {
                articleLoadRequestRef.current += 1;
            }
        };
    }, [articleId, toast]);

    // Load categories
    useEffect(() => {
        let active = true;
        const loadCategories = async () => {
            try {
                const data = await getCategoryList(); // 获取分类列表（包含未分类，因为未分类已入库）
                if (!active) return;

                const mappedCategories = data.map(mapEditorCategory);
                setCategories(mappedCategories);

                // 如果没有分类，默认选中未分类（如果存在），否则选中第一个分类
                if (!category && mappedCategories.length > 0) {
                    // 优先查找未分类
                    const uncategorized = mappedCategories.find(cat => cat.id === 'uncategorized');
                    // 如果找到未分类则选中，否则选中第一个分类
                    setCategory(uncategorized || mappedCategories[0]);
                }
            } catch {
                if (active) toast.error('加载分类失败');
            } finally {
                if (active) setLoadingCategories(false);
            }
        };
        loadCategories();
        return () => {
            active = false;
        };
    }, []); // 空依赖数组，只在组件挂载时加载一次

    const handleCreateCategory = async (name: string) => {
        const trimmedName = name.trim();
        if (!trimmedName) return null;

        try {
            const createdCategory = await createCategory({
                name: trimmedName,
                description: '',
                themeId: 'blue',
                iconKey: 'Folder'
            });
            const mappedCategory = mapEditorCategory(createdCategory);
            setCategories(prev => [...prev, mappedCategory]);
            setCategory(mappedCategory);
            toast.success('分类创建成功');
            return mappedCategory;
        } catch (error) {
            console.error('创建分类失败:', error);
            toast.error('创建分类失败');
            return null;
        }
    };

    // 根据文集ID加载父级文章列表的函数
    const loadParentArticlesByCollId = async (collId: string) => {
        const requestId = ++parentArticlesRequestRef.current;
        try {
            setLoadingParentArticles(true);
            const articles = await getArticles({collId});
            if (requestId !== parentArticlesRequestRef.current) return;
            // 转换文章列表为父级文章选项格式
            const parentOptions = [
                {id: 'root', title: '无 (作为顶级文章)'},
                ...articles.map(article => ({
                    id: article.articleId,
                    title: article.title
                }))
            ];
            setParentArticles(parentOptions);
        } catch (error) {
            if (requestId !== parentArticlesRequestRef.current) return;
            console.error('加载父级文章失败:', error);
            toast.error('加载父级文章失败');
            setParentArticles([{id: 'root', title: '无 (作为顶级文章)'}]);
        } finally {
            if (requestId === parentArticlesRequestRef.current) {
                setLoadingParentArticles(false);
            }
        }
    };

    // Load parent articles based on current anthology
    useEffect(() => {
        // 如果已经通过文章详情加载了父级文章列表，则跳过
        if (articleId && parentArticles.length > 1) {
            return;
        }

        const loadParentArticles = async () => {
            const collId = getCollId();
            if (!collId) {
                setParentArticles([{id: 'root', title: '无 (作为顶级文章)'}]);
                setLoadingParentArticles(false);
                return;
            }

            await loadParentArticlesByCollId(collId);
        };

        loadParentArticles();
    }, [getCollId(), toast, articleId]);

    // Global shortcut
    useEffect(() => {
        const handler = (e: KeyboardEvent) => {
            if (isPreviewShortcut(e)) {
                e.preventDefault();
                handleTogglePreview();
            }
        };
        window.addEventListener('keydown', handler);
        return () => window.removeEventListener('keydown', handler);
    }, []);

    // 新增：处理 AI 生成标签
    const handleGenerateTags = async () => {
        // 简单校验：如果没有标题和内容，不生成
        if (!title && content.length < 10) {
            toast.error('请先输入一些内容再生成标签');
            return;
        }

        setIsGeneratingTags(true);

        try {
            const newTags = await generateTagsWithAI(title, content);

            if (newTags.length === 0) {
                toast.error('AI 未能生成有效标签，请重试');
                return;
            }

            const mergedTags = Array.from(new Set([...tags, ...newTags]));
            setTags(mergedTags);
            toast.success(`已生成 ${newTags.length} 个标签`);
        } catch (error) {
            if (error instanceof AIConfigError) {
                toast.error(error.message);
                return;
            }
            toast.error('AI 生成标签失败');
        } finally {
            setIsGeneratingTags(false);
        }
    };

    // 新增：处理 AI 生成标题
    const handleGenerateTitle = async () => {
        if (!content || content.length < 10) {
            toast.error('文章内容太少，无法生成标题');
            return;
        }
        setIsGeneratingTitle(true);
        try {
            const newTitle = await generateTitleWithAI(content);
            if (newTitle) {
                setTitle(newTitle);
                toast.success('标题已生成');
            } else {
                toast.error('AI 未能生成标题');
            }
        } catch (error) {
            if (error instanceof AIConfigError) {
                toast.error(error.message);
                return;
            }
            toast.error('生成标题失败');
        } finally {
            setIsGeneratingTitle(false);
        }
    };

    // 修改：点击润色按钮，仅打开确认弹窗
    const handlePolish = () => {
        if (!content || content.length < 10) {
            toast.error('内容为空，无法润色');
            return;
        }
        setIsPolishConfirmOpen(true);
    };

    // 新增：确认润色后执行的逻辑
    const handlePolishConfirm = async () => {
        setIsPolishConfirmOpen(false); // 关闭弹窗
        setIsPolishing(true); // 开启加载状态（魔法动画）

        try {
            const polishedContent = await polishArticleWithAI(content);
            if (polishedContent) {
                setContent(polishedContent);
                toast.success('文章润色完成！');
            } else {
                toast.error('AI 返回内容为空');
            }
        } catch (error) {
            if (error instanceof AIConfigError) {
                toast.error(error.message);
                return;
            }
            toast.error('润色失败，请稍后重试');
        } finally {
            setIsPolishing(false);
        }
    };

    return {
        // Refs
        textareaRef, fileInputRef, attachmentInputRef,
        // State
        articleId, creationSource: articleId ? creationSource : undefined, contentFormat, articleAuthor,
        title, setTitle,
        content,
        category, setCategory,
        onCreateCategory: handleCreateCategory,
        categories,
        loadingCategories,
        parentArticle, setParentArticle,
        parentArticles,
        loadingParentArticles,
        tags,
        attachments, setAttachments,
        isSaving, isPreviewMode, isUploadingAttachment,
        isImageLinkModalOpen, isResourceImagePickerOpen, isVideoLinkModalOpen,
        showMenu, menuPosition, selectedIndex, setSelectedIndex,
        commands,
        showBubbleMenu,
        bubbleMenuPosition,
        isGeneratingArticleIllustration: articleIllustrationGeneration.status !== 'idle',
        canStopArticleIllustration: articleIllustrationGeneration.status === 'polling',
        onStopArticleIllustration: articleIllustrationGeneration.stopPolling,
        isArticleIllustrationSettingsOpen: articleIllustrationGeneration.isSettingsOpen,
        isLoadingArticleIllustrationSettings: articleIllustrationGeneration.isLoadingSettings,
        articleIllustrationSettings: articleIllustrationGeneration.settings,
        onCloseArticleIllustrationSettings: () => {
            pendingIllustrationInsertionRef.current = null;
            articleIllustrationGeneration.closeSettings();
        },
        showAiLineHint,
        aiLineHintPosition,
        isAiContinueOpen,
        aiContinuePosition,
        aiContinuePrompt,
        setAiContinuePrompt,
        isAiContinuing,
        handleSelectionChange,
        applyFormat,
        onGenerateArticleIllustration: openIllustrationSettingsForSelection,
        onConfirmArticleIllustrationGeneration: generateIllustrationForSelection,
        // Actions
        onSave: handleSave,
        onTogglePreview: handleTogglePreview,
        onAddTag: handleAddTag,
        onRemoveTag: handleRemoveTag,
        onBack: () => window.history.back(),
        // File Actions
        onImageUpload: handleImageChange,
        onAttachmentUpload: handleAttachmentChange,
        onRemoveAttachment: (id: string) => setAttachments(prev => prev.filter(a => a.id !== id)),
        onPaste: handlePaste,
        // Editor Actions
        onTextChange: handleTextChange,
        onKeyDown: handleKeyDown,
        onTextAreaFocus: updateAiLineHint,
        onTextAreaScroll: updateAiLineHint,
        onExecuteCommand: executeCommand,
        onCloseAiContinue: closeAiContinue,
        onSubmitAiContinue: submitAiContinue,
        // Image Link Actions
        onImageLinkConfirm: handleImageLinkConfirm,
        onImageLinkCancel: handleImageLinkCancel,
        onResourceImageSelect: handleResourceImageSelect,
        onResourceImagePickerClose: handleResourceImagePickerClose,
        // Video Link Actions
        onVideoLinkConfirm: handleVideoLinkConfirm,
        onVideoLinkCancel: handleVideoLinkCancel,
        isGeneratingTags,
        onGenerateTags: handleGenerateTags,
        isGeneratingTitle,
        onGenerateTitle: handleGenerateTitle,

        // AI Polish related (Updated)
        isPolishing,
        onPolish: handlePolish, // 点击按钮打开弹窗
        isPolishConfirmOpen,
        onPolishConfirm: handlePolishConfirm, // 弹窗确认后执行
        onPolishCancel: () => setIsPolishConfirmOpen(false), // 弹窗取消
        showTemplatePicker: !articleId && !sproutId && !templateChosen,
        onSelectArticleTemplate: applyArticleTemplate,
    };
};
